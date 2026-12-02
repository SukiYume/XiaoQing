# 03 - Plugin development

[中文](../03-plugin-development.md) | English

In this tutorial, you build `greet_demo`, a greeting command that works in QQ. You then give the same plugin a session, a schedule, and saved data, and finish by learning how to call other plugins. If you only need a function signature, go straight to the [API signatures](05-api-reference.md).

> [!TIP]
> Get the bot running with [Getting started](01-getting-started.md) first. If you only want a simple command, [Create a plugin in five steps](#create-a-plugin-in-five-steps) is all you need. Come back to the later sections when you need them.

## Plugin trust model

A plugin is trusted Python code. It runs in the same process as the bot and has the same operating-system permissions, so it can read any file the bot can read. Before you install a plugin, check where it came from and review its code.

Core gives each plugin its own configuration, secrets, and data directory. It grants capabilities (Core features a plugin can call) based on the plugin's declarations, limits how long calls can run and how many can run at once, and handles loading and shutdown.

> [!WARNING]
> These controls manage well-behaved plugins, but they cannot contain malicious code. In production, install only trusted plugins, run the bot with as few system permissions as possible, and have network services listen only on loopback. If a service needs outside access, put it behind a controlled reverse proxy.

Every call to a plugin entry point first goes through that plugin's execution gate. The gate controls how many calls run at once, how many can wait, and how long each one can take. Here is what happens when a user sends a command:

| Situation | What Core does | What the user sees |
|---|---|---|
| The limit on concurrent calls has been reached | Queues the new call | A normal reply once its turn comes |
| The queue is full too | Rejects the call immediately | `⚠️ 插件繁忙，请稍后重试（request_id：…）` |
| The call times out, including time spent in the queue | Cancels the call and rejects new ones during a cooldown. This is called circuit breaking | This call gets `⚠️ 插件执行超时，请稍后重试（request_id：…）`. Calls during the cooldown get `⚠️ 插件当前不可用，请稍后重试（request_id：…）` |
| Entry points raise exceptions several times in a row and reach the failure threshold | Rejects new calls during a cooldown | `⚠️ 插件当前不可用，请稍后重试（request_id：…）` during the cooldown |
| The plugin is reloading or has been unloaded | Accepts no new calls | `⚠️ 插件正在重载或已卸载，请稍后重试（request_id：…）` |

Only exceptions that escape an entry point count as failures. Errors that the plugin catches and reports to the user do not. For the limits and their defaults, see [plugin execution settings](06-configuration.md#plugin-execution-settings). For what happens when a plugin switches to a new version, see [Lifecycle](#lifecycle).

## Create a plugin in five steps

Let's build `greet_demo` from scratch. When you finish, sending `/greet_demo 小青` will make the bot reply `你好，小青！`. The examples use the real Chinese commands and replies.

### 1. Create the directory

Create a directory under `plugins/` with three files:

```text
plugins/greet_demo/
├── __init__.py
├── plugin.json
└── main.py
```

You can leave `__init__.py` empty. The directory name must match `name` in the manifest (`plugin.json`). It must also be a lowercase ASCII Python identifier: use only lowercase letters, digits, and underscores, do not start with a digit, and do not use a Python keyword.

### 2. Write the manifest

`plugin.json` tells Core the plugin's name, where its entry point is, and which commands it provides:

```json
{
  "schema_version": 1,
  "name": "greet_demo",
  "version": "0.1.0",
  "description": "问候示例",
  "entry": "main.py",
  "concurrency": "parallel",
  "commands": [
    {
      "name": "greet_demo",
      "triggers": ["greet_demo", "示例问候"],
      "effect": "read",
      "help": "向指定名字问好",
      "usage": "/greet_demo <名字>",
      "contexts": ["private", "group"],
      "examples": ["/greet_demo 小青"],
      "invalid_examples": ["/greet_demo"]
    }
  ],
  "schedule": [],
  "dependencies": []
}
```

`triggers` lists what users can send. Here, both `/greet_demo` and `/示例问候` work. Whichever trigger they use, your code receives the same fixed `name`. `help` and `usage` appear in `/help`. `effect: read` means that the command only reads data and does not change it. For details on every field, see the [Manifest reference](#manifest-reference).

### 3. Write the entry point

Put the following code in `main.py`. When a user's command matches, Core calls `handle()` and sends its return value back to the same chat:

```python
# plugins/greet_demo/main.py
from __future__ import annotations

from typing import Any

from core.interfaces import PluginContextProtocol
from core.plugin_base import segments


async def handle(
    command: str,
    args: str,
    event: dict[str, Any],
    context: PluginContextProtocol,
) -> list[dict[str, Any]]:
    # Trim surrounding whitespace; fall back to usage text when no name is given
    name = args.strip()
    if command == "greet_demo" and name:
        return segments(f"你好，{name}！")
    return segments("用法：/greet_demo <名字>")
```

If a user sends `/greet_demo 小青`, `command` is `greet_demo` and `args` is `小青`. `segments()` wraps the text in a message segment that QQ can send. If there is no name, the plugin replies with the correct usage.

As the plugin grows, you can split it into several files. Use relative imports within the plugin. For example, import from `formatters.py` in the same directory like this:

```python
from .formatters import format_greeting
```

### 4. Load the plugin

If the bot is not running, start it:

```bash
python main.py
```

If it is already running, have a bot administrator send `/reload`. Core reloads the plugins that are already loaded, then scans the plugin directory and loads new ones.

> [!NOTE]
> `/reload` clears every plugin's active sessions without calling [`close_session()`](#close_session).

To reload plugins automatically when their files change, turn on `enable_plugin_watcher`. It is off by default. Once enabled, it checks every `plugin_poll_interval` seconds, or every 3600 seconds by default. Some Python interpreters do not support live reload. If yours does not, the startup log shows a `plugin.hot_reload.unavailable` warning, the watcher does not run, and `/reload` does not reload plugins. Restart the bot after you change a plugin.

### 5. Verify the plugin

Send these messages in QQ, one at a time:

```text
/plugins
/help greet_demo
/greet_demo 小青
```

The first reply should list `greet_demo`, the second should show its usage, and the last should say `你好，小青！`. The new plugin owns both triggers, so `/示例问候 小青` should give you the same reply.

If the plugin is missing from the list, check `logs/xiaoqing.log`. Entries that start with `plugin.manifest.` mean that `plugin.json` has a problem or a dependency is missing. `plugin.load.failed` means that something went wrong while loading the code.

Before you submit your changes, run:

```bash
python -m compileall -q plugins/greet_demo
python -m pytest -q
python -m ruff check plugins/greet_demo
python scripts/format_code.py --check plugins/greet_demo
git diff --check
```

In order, these commands check syntax, tests, code quality, formatting, and extra whitespace. For the repository-wide checks and code style, see [Code and verification conventions](#code-and-verification-conventions).

## Code and verification conventions

The project supports Python 3.11 and later. In Python code, align adjacent assignments, keep expressions compact within 100 columns, and use Chinese comments to explain business boundaries. The implementation and regression tests together define public APIs, data formats, and what exceptions mean. If you change one, check the other.

### Formatting

You do not need to align code by hand. Let the script do it when you finish:

```bash
python scripts/format_code.py
```

Without a path, the script processes every code file tracked by version control, as well as new files that you have not added to Git yet. Use `--check` to check the code without changing it. To process only part of the repository, add a file or directory:

```bash
python scripts/format_code.py --check
python scripts/format_code.py plugins/greet_demo
```

The script only processes `.py`, `.js`, and `.ps1` files. It leaves HTML, CSS, Shell, VBS, and all other files alone.

| Files | What the script does | How it checks that the meaning has not changed |
|---|---|---|
| `.py` | Uses Ruff to format expression line breaks. It then aligns assignments and multiline keyword arguments on adjacent lines with the same indentation, as well as colons in adjacent dictionary items and fields with type annotations | Compares the AST before and after |
| `.js` | Uses Pygments to find `const`, `let`, and `var` declarations, then aligns assignments on adjacent lines | Compares the non-whitespace tokens before and after |
| `.ps1` | Uses Pygments to find `$variable =` declarations, then aligns assignments on adjacent lines | Compares the non-whitespace tokens before and after |

The script understands each language's syntax, so it does not change the contents of strings or comments. Formatted Python looks like this:

```python
owner_id    = event.user_id
timeout     = settings.timeout
retry_limit = settings.retry_limit
```

You still need to make these choices yourself:

- Use blank lines to separate independent blocks of logic. The script aligns only adjacent lines, so it stops at a blank line.
- Keep conditions, calls, and containers compact when they are easy to read within the line limit. Split complex expressions across several lines.
- In JavaScript, HTML, and PowerShell, keep each language's syntax and the existing indentation. Align only adjacent declarations that belong together.

### Shared code and comments

If two pieces of code look alike, compare who owns their state, what they do when something fails, and how long they live. Move them into a shared utility only when all three match. If they use different protocols, have different resource owners, or cross different transaction boundaries, keep those boundaries clear.

Before you remove unreachable branches, obsolete compatibility code, or unused imports, look for references in these four places:

- Callers
- Entries in `plugin.json`
- Dynamic loading
- Tests

Write comments in Chinese. Explain the details that are not obvious from the code:

- Units for time and money
- Who releases resources on cancellation
- The order of an atomic commit
- When a cache becomes invalid
- Permission boundaries
- Compatibility agreements

If a function name already explains a simple action, you do not need a comment. In tests, explain what triggers the behavior, what should happen, and how the test stays isolated.

### Verification and documentation

Test the modules you changed first. Then run the checks for the whole repository:

```bash
python scripts/format_code.py --check
python -m ruff check .
python -m mypy core plugins
python -m pytest -q -n auto --cov=core --cov=plugins --cov-report=term-missing
git diff --check
```

A good first test for `greet_demo` is this one. Save it as `tests/plugins/greet_demo/test_greet_demo.py`:

```python
# tests/plugins/greet_demo/test_greet_demo.py
import pytest

from plugins.greet_demo.main import handle


@pytest.mark.asyncio
async def test_greets_by_name():
    # Call the public entry point directly and assert on the returned message segments
    reply = await handle("greet_demo", "小青", {}, None)

    assert reply == [{"type": "text", "data": {"text": "你好，小青！"}}]
```

The test calls the public entry point `handle()` and checks only what it returns. You can change the code inside the function without changing this test, as long as the reply stays the same. This version of `handle()` does not use `context`, so passing `None` is fine. If an entry point needs Context, pass a test Context with the features it uses.

#### Where to put tests

Organize tests by feature:

| Location | What it tests |
|---|---|
| `tests/core` | Core behavior |
| `tests/transport` | Protocols and transport |
| `tests/plugins/<plugin>` | Plugins |
| `tests/integration` | How components work together |
| `tests/tooling` | Test helpers and packaged resources |

#### What to test

- Cover what the feature is expected to do: input, output, state changes, error handling, permissions, concurrency, and the lifecycle of its resources.
- For a business fix, add or update a case in that feature's tests. Do not keep a separate test just for one fix.
- Start from a public entry point: a command, service, scheduled task, or public function in a module.
- Use parameterized cases when several tests follow the same steps.
- Put test data in a temporary directory or database.
- Run the real JavaScript in web-client tests.
- Use sample URLs to test parsing, passing configuration, and access policies.
- Put substitutes and helpers shared by several test files in `tests/helpers/`. Test files must not import from each other.

#### Where to use substitutes

A substitute stands in for a real dependency during a test. Use one only at these boundaries:

- Network and external services
- The model gateway
- Message sending
- The clock
- Randomness
- Subprocesses
- Process-wide logging configuration
- The operating system
- Third-party libraries

Do not replace functions, constants, or module state that belong to Core or a plugin. The only exceptions are:

- **Pause concurrent work**: To stop concurrent work at an exact point, wrap that function in a barrier. Once the barrier opens, the original function must run as usual.
- **Inject a failure**: To test how an exact point handles failure when no real input can reach it, inject the failure there.
- **Reset state**: Reset module-level locks, caches, and background-task handles between tests.
- **Change a path**: Point a constant that names a fixed file location to a temporary directory instead.
- **Shorten a wait**: Shorten timeouts, polling intervals, and other waits so that tests do not have to wait in real time.
- **Lower a limit**: Lower a limit if reaching it would otherwise need a huge amount of input.
- **Simulate a missing dependency**: Set the flag for an optional dependency to unavailable so that you can test what happens without it.

#### What to assert

Check runtime results and whether data follows its agreed format. Leave these to code review rather than testing them:

- The exact wording of prompts, personas, help, and constants
- Documentation wording and comments
- Fixed provider domains
- Lists of removed files
- How the source is written

#### Duplicate-code check

`core`, `plugins`, `scripts`, and `main.py` must not contain two functions with identical bodies. This check runs with the other tests, or you can run it on its own:

```bash
python -m pytest tests/tooling/test_check_redundancy.py
```

The check ignores functions with fewer than 8 lines in their bodies. It also ignores interface declarations that contain only `...`, `pass`, or `raise NotImplementedError`. If it finds a duplicate, keep one copy and call it everywhere else. If the copies really need to stay separate, add the reason to `ALLOWED` in this test file.

#### Where to document things

| Document | What belongs there |
|---|---|
| README | How to use and configure it today |
| ARCHITECTURE | What each module does, how data moves, and who owns state and resources |
| Project manual | Public agreements |

Commands, permissions, and aliases must match `plugin.json`. If several modules share a rule, explain it in one place and link to it from the others.

## Plugin directories and distribution resources

The three files in `greet_demo` are enough for a simple plugin. With more commands or a template, you might use a layout like this:

```text
plugins/example/
├── __init__.py
├── plugin.json
├── main.py
├── handlers/
│   ├── __init__.py
│   └── commands.py
├── resources/
│   └── template.json
└── README.md
```

Each time a plugin loads, it creates a generation: the code and state for that load. Core takes a snapshot of these files so that it can tell if they change:

- All Python source files
- JSON files in the plugin's root directory
- Nested files listed in `watch_files`

Each generation imports Python code only from its own snapshot. If you edit a `.py` file after the plugin loads, the change takes effect only after a reload. For other JSON files, Core records whether they changed but does not keep their contents. If your plugin reads one, it gets the version currently on disk.

In the layout above, `resources/template.json` is not in the plugin's root directory. If you want the watcher to check it too, add it to `watch_files`. You can list up to 64 paths. They must be lowercase `.json` files and cannot be in the plugin's `data/` directory or in any `__pycache__/` directory:

```json
{
  "watch_files": ["resources/template.json"]
}
```

Save runtime data in `context.data_dir`, not in the plugin directory. If the project needs to ship a resource, declare it under setuptools `package-data` in `pyproject.toml` so that it ends up in the wheel and sdist. Resource-contract tests check that it does.

For `entry`, use a canonical `.py` path that starts in the plugin directory and uses `/` between folders, such as `main.py` or `handlers/main.py`. Do not use an absolute path, backslashes, `.`, or `..`. The entry cannot be `__init__.py`, and it cannot be in the plugin's `data/` directory or in any `__pycache__/` directory. Keep all source and resource files inside the real plugin directory. Links cannot point outside it.

## Manifest reference

You can start with the `plugin.json` for `greet_demo` and add features as you go. Look up a field here when you need it. Core rejects any fields not listed below, so a misspelled field name stops the plugin from loading.

### Top-level fields

| Field | Type | Default | Description |
|---|---|---|---|
| `schema_version` | `1` | `1` | Manifest format version. It can only be `1` |
| `name` | string | Required | The plugin name, which must match its directory |
| `version` | string | `0.0.0` | Plugin version |
| `description` | string | Empty | A summary shown to users |
| `author` | string | Empty | Author information |
| `entry` | string | `main.py` | Path to the Python entry point, starting from the plugin directory |
| `enabled` | boolean | `true` | Whether to load the plugin |
| `concurrency` | `parallel` / `sequential` | `parallel` | `parallel` lets several entry points run at once. `sequential` runs one at a time |
| `commands` | array | `[]` | Commands, which can have several levels of subcommands |
| `schedule` | array | `[]` | Scheduled tasks that use cron settings |
| `dependencies` | array | `[]` | Python modules the plugin imports |
| `watch_files` | array | `[]` | Extra files to add to the snapshot |
| `services` | array | `[]` | Services other callers can use |
| `uses_services` | array | `[]` | Services this plugin calls |
| `capabilities` | array | `[]` | Capabilities to request from Core |
| `forget` | string / `null` | `null` | The entry-point function Core calls when a scope is forgotten. See [`forget()`](#forget) |

If your plugin needs a third-party library, list the module name you import in `dependencies`. For example, you install `Pillow` but import it as `PIL`, so write:

```json
{
  "name": "PIL",
  "required": true,
  "description": "图片处理"
}
```

Each dependency has three fields:

| Field | Type | Default | Description |
|---|---|---|---|
| `name` | string | Required | A Python module name that Core can find without importing the module. It cannot start with `plugins` |
| `required` | boolean | `true` | Whether the plugin can load without this module. With `true`, it cannot. Use `false` if the plugin can still show its help or run with fewer features without it |
| `description` | string / `null` | `null` | What the plugin uses this dependency for |

Core checks that these modules are available before it imports the plugin, but it does not install them. Install them with `requirements.txt`, a project extra, or your environment's own package manager. If a required module is missing when you reload a running plugin, Core skips the reload and keeps the old version running.

`dependencies` is only for Python modules. To use another plugin's features, use `services` and `uses_services`. During loading, Core checks the service's owner, callers, and callback. It checks whether the service is currently available each time you call it.

### Command fields

`greet_demo` has one top-level command. Top-level commands can use these fields:

| Field | Type | Default | Description |
|---|---|---|---|
| `name` | string | Required | A fixed command name, also used in its command code |
| `triggers` | string[] | Required | One or more unique top-level triggers. They are case-sensitive |
| `help` | string | Required | A short description of the feature |
| `usage` | string | `/<first trigger>` | Complete usage |
| `admin_only` | boolean | `false` | A shortcut for a top-level command that only bot administrators can use. `true` sets `permission` to `bot_admin` |
| `permission` | `public` / `bot_admin` / `group_admin` | `public` | Who can use it |
| `contexts` | Array of `private` / `group` | Both | Where people can use it |
| `priority` | integer | `0` | Priority among top-level commands. Higher values match first |
| `examples` | string[] | `[]` | Up to 16 valid examples |
| `invalid_examples` | string[] | `[]` | Up to 16 examples with incorrect arguments, contexts, or permissions |
| `effect` | `read` / `write` / `send` / `delete` / `execute` | Not declared | What the command does: only reads, changes data, sends something out as XiaoQing, removes data that cannot be recovered, or runs code from its arguments. See below |
| `subcommands` | array | `[]` | Subcommands |

If a command can do several things, split them into subcommands. Those can have subcommands of their own. Each subcommand uses these fields:

| Field | Type | Default | Description |
|---|---|---|---|
| `name` | string | Required | A canonical name that is unique at this level. Matching ignores case |
| `aliases` | string[] | `[]` | Other names, each unique at this level. Matching ignores case |
| `help` | string | Required | A short description of the feature |
| `usage` | string | Required | Complete usage |
| `match` | `prefix` / `exact` | `prefix` | `prefix` allows other arguments after the command. `exact` does not; if there is more text, matching stops at the parent command |
| `permission` | Permission enum | Parent's value | Can be stricter than the parent's |
| `contexts` | Array of contexts | Parent's value | Can include fewer places than the parent's |
| `examples` | string[] | `[]` | Up to 16 valid examples |
| `invalid_examples` | string[] | `[]` | Up to 16 invalid examples |
| `effect` | `read` / `write` / `send` / `delete` / `execute` | Leaf commands inherit from their parent; commands with subcommands do not | See below |
| `subcommands` | array | `[]` | Subcommands at the next level |

For example, the `example` plugin can have a to-do command for viewing and adding tasks:

```json
{
  "name": "todo",
  "triggers": ["todo", "待办"],
  "help": "管理待办",
  "usage": "/todo <subcommand>",
  "effect": "read",
  "examples": ["/todo list"],
  "invalid_examples": ["/todo mystery"],
  "subcommands": [
    {
      "name": "list",
      "help": "查看待办",
      "usage": "/todo list",
      "match": "exact",
      "effect": "read",
      "examples": ["/todo list"],
      "invalid_examples": ["/todo list extra"]
    },
    {
      "name": "add",
      "aliases": ["新增"],
      "help": "添加待办",
      "usage": "/todo add <内容>",
      "effect": "write",
      "examples": ["/todo add 写周报"],
      "invalid_examples": ["/todo add"]
    }
  ]
}
```

Core gives the command that adds a task the fixed code `example.todo.add`. The code combines the plugin name `example`, command name `todo`, and subcommand name `add`. Use `context.command_invocation` to see which subcommand matched and which arguments remain. See [`handle()`](#handle) for an example.

Keep these rules in mind for nested commands:

- All commands in one plugin can have at most 8 levels and 512 nodes in total.
- If a parent and subcommand have different permissions, Core uses the stricter one. `group_admin` allows the current group's owner and administrators, as well as bot administrators. `bot_admin` allows only bot administrators.
- A subcommand works only where both it and its parent are allowed. If they have no place in common, the plugin does not load.

When more than one command could match, Router compares `priority` first, then trigger length. If two plugins use the same trigger and the same `priority`, Core raises `CommandConflictError`. The plugin that tried to load later fails to load, while the one already using the trigger keeps working.

> [!WARNING]
> Be careful when you add a trigger to a running plugin. If you change `plugin.json` and reload, and the new trigger conflicts with another plugin, the old version of your plugin does not come back. Fix the conflict and restart the bot. See [Lifecycle](#lifecycle) to learn why.

#### Command effect

`effect` describes what a command does. Callers such as the agent rely on this declaration, so they do not need special code for each plugin. Choose one of these values:

| Value | When to use it |
|---|---|
| `read` | The command only looks something up or calculates a result, and replies only in the current chat |
| `write` | It adds or changes data or state, including a user's records, settings, external devices or services, and background jobs. Marking something as done or canceled, when the record stays, also counts, as does editing or turning something on or off |
| `delete` | It removes data, records, or credentials that the person cannot get back with ordinary commands. Examples include deleting a record, clearing a list, signing out or revoking a saved credential, overwriting a secret, forgetting data, and resetting something |
| `send` | It sends something as XiaoQing outside the current chat, such as to another chat, another person, or an external service |
| `execute` | It runs code or commands from its arguments, so those arguments determine what happens. This covers Python, shell, and server commands. It also covers a request that a coding assistant, smart device, or another agent carries out |

Choose the effect based on what the handler actually does, not just the command name. If one command can either write or delete, depending on its arguments, use `delete`. For example, if `set <value>` and `set clear` use the same node, declare `delete`. Every command in the shipped plugins has an effect.

If you leave out `effect`, the result depends on whether the command has subcommands:

- A **leaf command** has no subcommands and inherits its parent's declaration.
- A **command group** has subcommands, and can be a top-level command. It uses only its own declaration. If it has none, its effect is undeclared.

Command groups do not inherit because their handlers often choose an action from the arguments themselves. Suppose the handler recognizes `del`, but its subcommand is missing from the manifest. `/todo del 1` would then match only `/todo`. If Core used an inherited `read` effect here, it would treat the deletion as a lookup.

A group's `effect` must therefore describe only what the group itself does. Before you use `read`, check both of these:

1. With no arguments or with arguments it does not recognize, the group does not change any data.
2. Every word that makes the handler change data, including every alias, has its own subcommand marked `write`, `delete`, `send`, or `execute`.

Otherwise, use this table:

| What the group's own handler does | What to declare |
|---|---|
| You cannot confirm the two points above, or the handler writes by default, for example by parsing free text and saving the result | `write` |
| It deletes data | `delete` |
| It runs code from its arguments | `execute` |

If you declare a group as `write`, `delete`, or `execute`, give every subcommand its own effect. Otherwise, leaf commands will inherit the group's effect.

XiaoQing Agent uses `effect` in these ways:

- It does not run exactly the same `write`, `delete`, `send`, or `execute` command twice within one task. It can repeat read commands. Some write commands, such as stepwise undo, have the same text but do something different each time. Still declare them as `write`. If the agent needs to repeat one, it asks the person who started the task first.
- When a scheduled task starts, nobody is there to confirm. The agent follows these rules:

| Command | When nobody is there |
|---|---|
| `read` | Runs immediately |
| `write` | Becomes a pending approval and waits for the person who started it to approve it in private chat, unless they said that this chain of scheduled tasks can use that command code without asking |
| `execute` | Also waits for their approval in private chat. They can exempt only the exact same command text |
| `delete`, `send`, or any command with no declaration anywhere in its path | Always waits for their approval in private chat. There are no exceptions |

For the full rules, see [xiaoqing_agent (Chinese)](../../plugins/xiaoqing_agent/README.md#定时任务).

### Schedule fields

To have `greet_demo` send a greeting at 8 every morning, add this item to its `schedule` array:

```json
{
  "handler": "scheduled_daily",
  "id": "greet_demo.daily",
  "cron": {"hour": 8, "minute": 0},
  "delivery": "broadcast",
  "group_ids": [123456789],
  "description": "每日问候",
  "enabled": true
}
```

The time follows the timezone configured for the bot. When the task is due, Core calls `scheduled_daily()` in `main.py`. See [Schedule functions](#schedule-functions) for its code. `123456789` is a placeholder. Do not put a real group ID in `plugin.json`, because the file is part of the repository. The section below shows how to put real IDs in your deployment configuration instead.

| Field | Type | Default | Description |
|---|---|---|---|
| `handler` | string | Required | A public async function in the entry module |
| `cron` | object | Required | APScheduler `CronTrigger` arguments |
| `id` | string / `null` | `null` | A task ID that is unique within the plugin. Uses `handler` when omitted |
| `delivery` | `broadcast` / `targeted` / `reply` / `silent` | `broadcast` | How Core sends the result |
| `group_ids` | positive integer[] / `null` | `null` | The groups to send to, without duplicates. Uses `default_group_ids` when omitted |
| `description` | string / `null` | `null` | What the task does |
| `enabled` | boolean | `true` | Whether the task is enabled |

When a plugin loads, Core checks its delivery mode and `group_ids`. Scheduler then checks the handler, cron settings, and task ID.

> [!WARNING]
> What happens when the handler, cron settings, or task ID is invalid depends on when the problem appears. If it appears during startup, the whole bot fails to start. If it appears when you load or reload a plugin while the bot is running, the log shows a `plugin.change_handler.failed` warning. None of that plugin's scheduled tasks will run, but its commands will still work.

`delivery` controls what happens when the task is due:

| Mode | Best for | What Core does |
|---|---|---|
| `broadcast` | Sending the same content to every group | Sends the segments returned by the handler to all of the task's target groups |
| `targeted` | Sending different content to each group, or sending someone a private message | Accepts `ScheduledDelivery` results from the handler. Group targets must be among this task's target groups. Private targets are also allowed, but their QQ numbers must be positive integers |
| `reply` | Replying to a request whose result takes a while | Accepts `ScheduledDelivery` results and sends them to the chat that the plugin recorded for the request. Group targets do not have to be in the group list. This Context cannot send messages on its own |
| `silent` | Maintenance only | Runs the handler, uses no send targets, and ignores the return value. This Context cannot send messages on its own |

For `broadcast` and `targeted`, Core checks these places in order and uses the first one that sets the target groups:

1. `config.plugins.<plugin>.schedules.<schedule ID>.group_ids` in the deployment configuration
2. `group_ids` in the task
3. Global `default_group_ids`

The schedule ID is the task's `id`, or its `handler` if there is no `id`. For example, to set the groups for `greet_demo.daily` in your own deployment, merge this into `config.json`, then replace the placeholder with a real group ID:

```json
{
  "plugins": {
    "greet_demo": {
      "schedules": {
        "greet_demo.daily": {"group_ids": [123456789]}
      }
    }
  }
}
```

If you use an empty list in the deployment configuration, the task sends to no groups. Messages go out in the order listed in `group_ids`. Core looks up the target groups each time the task runs, so after changing the configuration, send `/reload` to apply it.

`silent` and `reply` have no target groups, so do not set `group_ids` for them. Reloading a plugin replaces all of its own scheduled tasks.

## Runtime entry points

An entry point is a function that Core finds by name in `main.py`. So far, `greet_demo` has only `handle()`. Add any of the others below when you need them. If the module has no `handle()`, the commands in `plugin.json` are not registered, and the log shows a `plugin.load.missing_handle` warning.

### `handle()`

When a user's command matches this plugin, Core calls:

```python
async def handle(command, args, event, context): ...
```

- `command`: The fixed name of the top-level command in the manifest.
- `args`: Everything after the top-level trigger.
- `event`: The original OneBot event.
- `context`: The Context for this call. It includes the current plugin, user, group, and request ID.

If the command has subcommands, first check which one Core matched and which arguments remain:

```python
# Read the permission-checked command node and remaining arguments resolved by Core
invocation = context.command_invocation
node_name  = invocation.node.name
arguments  = invocation.arguments
```

With the to-do command above, `/todo add 写周报` gives you `node_name == "add"` and `arguments == "写周报"`.

If you only need to choose between first-level subcommands, this helper is simpler:

```python
# plugins/example/main.py
from core.router import resolve_context_subcommand

# Dispatch by Core's resolved subcommand so permission checks cannot be bypassed
action, arguments = resolve_context_subcommand(context, "example.todo", args)
if action == "add":
    return segments(f"记下了：{arguments}")
return segments("用法：/todo <subcommand>")
```

The second argument is `<plugin>.<command>`. The function returns the canonical name of the subcommand Core matched and the arguments after it. If the user types the alias `新增`, you still get `add`. If Core stops at the root command, the name is an empty string.

> [!WARNING]
> Always use Core's result to choose a subcommand. Core splits only on whitespace as it moves through the command levels, then checks permissions and contexts for the node it matched. If you use `parse()` to handle quotes, `--`, or options and choose a subcommand yourself, you could run one whose permissions Core never checked. Use `parse()` only for the arguments after the subcommand.

#### Argument parsing

`greet_demo` takes only a name, so `args.strip()` is enough. Use Core's parsers when you need quotes, options, or integers within a certain range:

```python
from core.args import parse, parse_int, tokenize

# Parse positional arguments, flags, and bounded integers
parsed  = parse(args)
target  = parsed.first
limit   = parse_int(parsed.opt("limit"), minimum=1, maximum=100)
verbose = parsed.has("v")
words   = tokenize(args, strict=True)  # Raises ValueError on unclosed quotes
```

If the user enters `"小 青" --limit 5 -v`, `target` is `小 青`, `limit` is `5`, and `verbose` is `True`.

- `parse()` handles single-letter short options, ASCII long options, and `--key=value`. Everything after `--` becomes a positional argument.
- `tokenize()` splits text into words. By default, an unclosed quote makes it split on whitespace. If the command requires quotes to be closed, pass `strict=True`. An unclosed quote will then raise `ValueError`.
- `parse_int()` accepts only ASCII decimal integers and checks their range. It returns an `int` if the value is valid, or `None` if it is invalid or out of range.

For all the returned fields, see [argument parsing](05-api-reference.md#argument-parsing).

### `handle_session()`

Sometimes a command needs to ask a question and wait for the answer. To do this, create a session in `handle()`. Core then sends that person's next messages in the same chat to this entry point first. Messages that contain only a URL or the bot's name are exceptions. They go to their own entry points, as explained in [Entry selection order](#entry-selection-order):

```python
async def handle_session(text, event, context, session): ...
```

`text` is the user's new message, and `session` is a working copy that you can change. Read it with `session.get()` and change it with `session.set()`. When the function returns normally, Core saves all your changes at once. If it raises an exception, Core discards those changes, calls [`close_session()`](#close_session), and ends the session.

> [!WARNING]
> Do not call `context.update_session()` inside `handle_session()`. Core has already opened a session transaction for this call. Opening another one raises `RuntimeError` and ends the session. Use `context.update_session()` in `handle()` or a background task instead, as shown in [Sessions](#sessions).

What you return also decides what Core does next:

- Return a list of message segments, and Core sends it to the user. If you have nothing to say, return an empty list, `[]`. Either way, Core does not look for a command.
- Return `None`, and Core tries to match the message to a command.
- If you return a string, Core logs a `session.invalid_result` warning, drops the string, and tries to match a command. Use `segments("text")` instead.

In all three cases, Core saves your changes to `session`.

### `close_session()`

If a session holds connections, background tasks, or other resources, release them here. If you do not define this function, the session simply ends:

```python
async def close_session(event, context, session): ...
```

Core calls it only in these cases:

- The user sends an exit word.
- The user can no longer use any of the plugin's top-level commands.
- `handle_session()` raises an exception.
- The command runner discards a one-time session that a command opened.

If this function raises an exception, Core logs it and still ends the session.

> [!NOTE]
> Core does not call it when a session times out, when your plugin calls `end_session()`, or when `/reload` clears sessions. If a resource must be released in those cases too, do not rely only on `close_session()`.
>
> Core also skips it when `handle_session()` times out or the gate blocks the call. Any changes from that call are lost, but the session stays active.

### `handle_smalltalk()`

If the plugin is configured as the `smalltalk_provider` (the plugin that handles casual chat), Core sends ordinary conversation here:

```python
async def handle_smalltalk(text, event, context): ...
```

### `observe_message()`

Add this entry point if your `smalltalk_provider` needs to follow the surrounding conversation:

```python
async def observe_message(clean_text, event, context): ...
```

Core calls it after deciding whether to process a message, but before handling URLs. This lets it see ordinary group messages that are not addressed to the bot. Core ignores the return value.

It does not receive URLs, commands, text that starts with a command prefix, or messages sent to an active session.

### `handle_url()`

When a message contains only a link, the plugin named `url_parser` handles it:

```python
async def handle_url(url, event, context): ...
```

### `call_bot_name_only()`

The current `smalltalk_provider` can handle messages that only call the bot by name:

```python
# plugins/greet_demo/main.py
async def call_bot_name_only(context):
    # Return a short acknowledgement when the user only calls the Bot's name
    return segments("我在")
```

This includes a message with only the bot's name, or only an `@` mention of the bot with no picture. People usually send one to check whether the bot is there, so it should answer quickly. Core calls this entry point directly instead of `handle_smalltalk()`.

`xiaoqing_chat` picks a random reply from `bot_name_only_replies` and records it in the chat history once sent. If the same person sends another message within a minute, it counts as talking to her. If they already have more messages waiting, she skips this reply and moves on to those messages.

### Entry selection order

Dispatcher cleans up the message, decides whether to process it if it came from a group, then checks the entry points in this order:

1. If the message contains only a URL, it calls `handle_url()`.
2. If it only calls the bot by name, it calls `call_bot_name_only()`.
3. If there is an active session, it calls that plugin's `handle_session()`. If the result is `None`, Core goes on to look for a command.
4. If a command matches, it calls `handle()`.
5. Otherwise, ordinary text goes to the current `smalltalk_provider`'s `handle_smalltalk()`.

When a group is muted, Core skips `handle_url()` and `handle_smalltalk()`. Everything else works as usual.

If a message starts with a command prefix followed by a letter but no command matches, Core replies with `❓ 未知命令: /…` and points the user to `/help`.

### Lifecycle

Use these functions if your plugin needs to open a database, start background tasks, or run a web server when it loads:

```python
async def init(context): ...


async def shutdown(context): ...
```

`init()` creates all of the plugin's resources. `shutdown()` closes tasks, connections, databases, and web servers in reverse order, starting with whatever was created last. Each function has 30 seconds to finish and must also stay within the execution gate's time limit. Core makes this generation's entry points available only after `init()` succeeds.

During a live reload, Core replaces the old generation as follows:

1. It checks the new `plugin.json` and takes a snapshot of the plugin files. If `plugin.json` is invalid or missing, or `enabled` is now `false`, Core stops the old version and the reload ends there. If only a required dependency is missing, or Core cannot read `plugin.json`, the old version keeps running.
2. The old version stops accepting new calls. Core cancels calls that are already running and waits for them to clean up. By default, it waits up to 5 seconds. You can change this with `drain_timeout_seconds`.
3. Core calls the old version's `shutdown()`.
4. Core imports the new version and runs its `init()`. New calls go to the new version only after this succeeds.

Running coroutines must therefore let cancellation through and release their resources within 5 seconds. For example, use `async with`, or clean up in a `finally` block.

> [!WARNING]
> The new version may not be able to take over:
>
> - **Core can restore the old version** if `plugin.json` did not change and either the entry file has a syntax error or the new version's `init()` fails. Core cleans up the new version, restores the old one, and runs the old version's `init()` again. If the new version's `init()` failed, Core calls its `shutdown()` first. This means that `shutdown()` must still work when `init()` has finished only part of its work.
> - **You need to restart the bot** if you changed `plugin.json` and the new version could not take over, or if module code raises an exception partway through an import. The same applies if either version does not finish cleaning up in time, or its `shutdown()` fails. Core disables the plugin and logs `plugin.quarantined`. From then on, `/reload` does not reload any plugin. Fix the problem and restart the bot.

### Schedule functions

The `greet_demo.daily` task above uses `broadcast`, so add the matching handler to `main.py`:

```python
# plugins/greet_demo/main.py
async def scheduled_daily(context):
    # Under broadcast delivery, Core sends this return value to every target group
    return segments("早上好")
```

No user sent a message here, so the schedule Context uses the system identity. It also includes the target groups declared for the task. When the function returns message segments, Scheduler sends them to every target group.

To send different content to each group, change `delivery` to `targeted` and return one `ScheduledDelivery` for each group:

```python
# plugins/greet_demo/main.py
from core.delivery import ScheduledDelivery


async def scheduled_group_status(context):
    # Under targeted delivery, return one ScheduledDelivery per target group
    return [
        ScheduledDelivery.group(group_id, segments(f"群 {group_id} 状态正常"))
        for group_id in context.default_groups()
    ]
```

For a private message, use `ScheduledDelivery.private(user_id, message)`.

Use `reply` when someone asks for something that will take a while. Handle it in two steps:

1. While handling the request, save the current chat in the plugin's data. Save the group ID for a group or the QQ number for a private chat.
2. When the result is ready, return a `ScheduledDelivery` for that chat from the scheduled task.

The result goes back to the group or private chat where the person asked. You do not need to list that group in the deployment configuration.

> [!WARNING]
> Core does not check whether anyone in the target chat actually made a request. Your plugin must send only to chats that it recorded from request events.

#### Confirm before sending, then settle

After you return a `ScheduledDelivery`, it may have to wait while earlier messages are sent and their receipts arrive. Meanwhile, the person might turn the feature off or reset the chat, or the plugin might reload. You can define one function to check again just before sending, and another to save the plugin's own state afterward. Give both function names to `ScheduledDelivery`, and use `payload` for any plain data they need. If you use `settle`, you must be able to save this data as JSON:

```python
from core.delivery import ScheduledDelivery
from core.interfaces import DeliveryTarget

delivery = ScheduledDelivery(
    DeliveryTarget("private", user_id),
    tuple(segments(text)),
    confirm = "confirm_delivery",  # async def confirm_delivery(payload, context) -> bool | dict
    settle  = "settle_delivery",  # async def settle_delivery(payload, delivered, message_ids, ticket, context)
    payload = {"chat_id": f"u{user_id}", "text": text},
)
```

Put both functions in the entry module. Core keeps unsettled records in `<data_root>/scheduled_receipts/` and handles each message in this order:

1. If you use `settle`, Core records the message first.
2. Core calls `confirm`. If it returns `True` or a dictionary, Core sends the message. That dictionary is called a ticket. If it returns anything else or raises an exception, Core does not send the message and settles it as not delivered.
3. Core saves the ticket before handing the message to the transport layer. With `settle`, you must be able to save both the ticket and `payload` as JSON.
4. When the result is known, Core saves it with the message IDs, then calls `settle`. Normally, it calls `settle` once per message.

In addition to `payload` and `context`, `settle` receives:

| Argument | Value | Meaning |
|---|---|---|
| `delivered` | `True` | The message was delivered |
| `delivered` | `False` | It was not sent, including when confirmation failed |
| `delivered` | `None` | The result is unknown |
| `message_ids` | A group of IDs | The IDs of all actual messages confirmed as sent |
| `ticket` | A dictionary returned by `confirm` | The message may be sent with this ticket |
| `ticket` | `{}` | `confirm` returned `True`, or you did not set `confirm` |
| `ticket` | `None` | The message never reached the transport layer |

As with `forget`, Core looks up these functions by name each time, in whichever generation is loaded. Their Context has the same identity as the scheduled task. If the plugin reloads after returning a message, the new version confirms and settles it, so it cannot change the old version's cached data. Suppose `confirm` reserves something, such as a claim ID or token, that `settle` needs to release. Put it in the ticket so that the new version knows what to release.

- If the plugin is not loaded when it is time to confirm, the message is not sent.
- If the plugin is not loaded when it is time to settle, Core keeps the saved result and waits for any reload in progress. If the plugin was disabled or unloaded, Core waits until it loads again. Core also picks up where it left off after the bot restarts.
- If `settle` raises an exception while the plugin is loaded, Core tries again in 60 seconds. If the plugin is not loaded, Core tries again when it loads. `settle` may receive the same result more than once, so use an ID in `payload` to prevent duplicate work.
- If the process stops, Core settles unfinished messages when it recovers. A message that reached the transport layer without a final receipt has an unknown result. A message that never reached it was not delivered.
- If someone asks to forget this chat, Core deletes its unsettled records and no longer calls `settle`. It also does not send a message that is being confirmed at that time.

You cannot use `settle` and `receipt` together. `receipt` is a delivery receipt built with closures. See [Message returns](#message-returns) for details.

#### Maintenance only

If you only need to clean up data, refresh a cache, or release resources, use `silent`. Return `None` when you finish.

### `forget()`

If your plugin stores data for people (`u<QQ>`) or groups (`g<group>`), it needs a way to clear that data when someone resets their chat. Set `"forget": "forget"` in `plugin.json`, then add this function to the entry module:

```python
async def forget(scope: str, context) -> None:
    ...  # delete this scope's data; raise when it cannot
```

For example, if `greet_demo` remembers the last name each person used, it can keep one file for each scope. This function deletes that file and its backup:

```python
# plugins/greet_demo/main.py
from core.atomic_store import AtomicJsonStore
from core.plugin_base import run_sync


async def forget(scope: str, context) -> None:
    # Remove both the main file and its .bak backup so forgotten data cannot recover
    store = AtomicJsonStore(context.data_dir / "names" / f"{scope}.json")
    await run_sync(store.path.unlink, missing_ok=True)
    await run_sync(store.backup_path.unlink, missing_ok=True)
```

Core calls it when someone sends `/xc reset`. `scope` depends on where they send the command: in a private chat, it is that person's own `u<QQ>`; in a group, it is the group's `g<group>`.

Core finds every plugin in the plugin directory that declares `forget` in `plugin.json`, then acts according to its current state:

| Plugin state | What Core does |
|---|---|
| Loaded | Calls all loaded plugins at the same time, with a lifecycle identity and a 10-second limit for each plugin |
| Loaded, but it raises an exception, times out, or is shutting down | Saves the plugin and scope in `<data_root>/forget_pending.json`, then tries again every 5 minutes until the data is cleared |
| Not loaded, with files in its data directory | Does not call it. Core adds it to the same list and tries again as soon as the plugin loads or reloads |
| Not loaded, and its data directory is missing or empty | Skips it because it has never saved anything. Core does not record it or include it in the reply |

A plugin might not be loaded because it is disabled, failed to load, has a missing dependency, or is reloading. Its data directory is the `context.data_dir` that Core provides under the data root. Because Core may retry, `forget()` can run more than once. If there is nothing left to delete, just return. If `plugin.json` declares `forget` but the entry module does not define that function, the plugin will not load. Once you fix it and the plugin loads, Core clears any scopes it saved for that plugin.

**Delete data only from this scope:**

- A private scope contains data about that person. A group scope contains data shared by the group.
- Resetting a private scope does not delete data about that person from a group.
- Users' scheduled tasks are stored in Core's own schedule. Core removes them when someone resets their private chat. It also removes unfinished scheduled-delivery records for the scope, whether it is private or a group.

**Delete backups and tracking records too.** If you use `AtomicJsonStore`:

- If each scope has its own file, delete both the main file and `<name>.bak`.
- If several scopes share one file, remove the entries for this scope, then write the whole file back with `write_with_backup()`. Do this even if there are no entries for the scope. The `.bak` file that `write()` leaves behind contains the previous version, which may still have the old data.
- Delete tracking records for the scope too, such as which messages were pushed, whether old data was imported, or a watermark after a certain time.
- You can keep only the generation counter that blocks writes started before the reset but finished afterward. If you delete it, the counter goes back to its initial value, and those old tasks cannot tell that the scope was cleared.

## PluginContext

Core passes a `context` each time it calls your plugin. It tells you who made the call and gives you the plugin's own settings and available features. The sections below cover the features you will use most. For full signatures, see the [API reference](05-api-reference.md#plugincontext).

### Identity and paths

```python
context.plugin_name
context.plugin_dir
context.data_dir
context.current_user_id
context.current_group_id
context.principal
context.request_id
```

`plugin_name`, `plugin_dir`, and `data_dir` are the plugin's name, source directory, and writable data directory. The others tell you who made the call and where it came from. `current_user_id` is the user's QQ number. `current_group_id` is the group ID, or `None` in a private chat. Lifecycle and scheduled calls have no current user or group, so both values are `None`. `principal` is the identity issued by Core. Use `request_id` to find the request in the logs. `init()`, `shutdown()`, and `forget()` are not part of a request, so their request ID is `None`.

### Configuration and secrets

Use these methods when you need just one value:

```python
# Read this plugin's own public setting and secret by dotted path
model   = context.get_config("ai.default_model")
api_key = context.get_secret("provider.api_key")
```

Paths start in the plugin's own namespace. When `greet_demo` reads `ai.default_model`, the full path is `config.plugins.greet_demo.ai.default_model`.

If an operation needs several values, take a snapshot first. Even if the settings change during the operation, all its values will come from the same version:

```python
# Take one read-only snapshot so multiple fields stay on the same revision
settings = context.get_settings_snapshot()
config   = settings.plugin_config(context.plugin_name)
secrets  = settings.plugin_secrets(context.plugin_name)
revision = settings.revision
```

- `settings.config` contains only the shared fields (`bot_name`, `command_prefixes`, `default_group_ids`, `timezone`, and `require_bot_name_in_group`) and the current plugin's public namespace.
- `settings.secrets` contains only sensitive business settings from the current plugin's namespace.
- `plugin_config()` and `plugin_secrets()` return the plugin's business settings directly from those two views.

Core capabilities handle privileged operations such as reading administrator secrets, getting OneBot media, and subscribing to configuration changes.

You can also get the current time and default target groups from Context:

```python
now = context.now()
group_ids = context.default_groups()
```

`now()` uses the bot's configured timezone. The result of `default_groups()` depends on how the plugin was called:

| Call type | Result |
|---|---|
| A `broadcast` or `targeted` scheduled task | The target groups Core found for this task |
| A `reply` or `silent` scheduled task | An empty list |
| A command or lifecycle call | The global `default_group_ids` |

### Logs and metrics

Use a standard-library logger with `core.log.LogEvent`. `PluginContext` does not provide a logger:

```python
# plugins/greet_demo/main.py
import logging

from core.log import LogEvent

log = logging.getLogger(__name__)

# Emit structured events: body text is redacted to length + fingerprint, exceptions keep type and location
log.info(LogEvent("reply.done", chat_id=chat_id, elapsed_s=1.23, reply=text))
log.warning(LogEvent("fetch.failed", source="baike", error=exc))
log.info(LogEvent("cache.cleared"))
```

The logger's name is the module name, such as `plugins.<plugin>.<module>`. To show only warnings and errors from every module in `greet_demo`, set `plugins.greet_demo` in the `levels` map under [logging settings](06-configuration.md#logging-settings). Use the full module name to change just one module.

The message part of the first log line looks like this:

```text
reply.done chat_id=123 elapsed_s=1.23 reply="<17ch #5948c5c6>"
```

`LogEvent(name, **fields)` hides sensitive content as soon as you create it, then builds the log text. Fields appear in the order you pass them. If there are none, only the event name appears. Values that contain a space, a quote, or `=` are JSON-quoted in the log. The object keeps only the redacted result, so `str()`, `repr()`, and the fallback output after a formatting error never see the original values.

Use lowercase ASCII for event names, in the form `<area>.<action>[.<result>]`. For example, use `reply.done`, `fetch.failed`, or `proactive.skip`. The logger name is already on the log line, so do not add the plugin name.

Core uses the first row below that matches a field's value:

| Value | Output |
|---|---|
| `None` | Omits the field |
| Bool | `true` / `false` |
| Number: int, float, and other numeric types (`IntEnum`, `Decimal`, `Fraction`, numpy scalars) | A plain number, such as `count=3` or `ratio=0.25` |
| `date`, `datetime`, `time` | ISO text, such as `day=2026-11-17` |
| Exception instance or `core.log.ExceptionSummary` | Expands into fields such as type, location, and status. See below |
| `dict` | Expands each item and writes the keys as `parent.child` |
| List, tuple, set | `[N items]` |
| Bytes | Length and fingerprint |
| A string under a credential key or a body key | Length and fingerprint |
| A string under any other key that fully matches `[A-Za-z0-9_.:/@+-]{1,128}` | The original value |
| Any other string (with spaces, Chinese, control characters, or more than 128 characters), or another object (such as `Path` or a custom object) | Length and fingerprint. A `Path` has the same fingerprint as `str(path)` |

Core checks the full key name to decide whether it is a credential or body key. For a dictionary, it checks the full name after expanding the keys.

- **Credential keys**: Core splits the key at each `_` and `.`. It is a credential key if any part is `token`, `secret`, `password`, `passwd`, `cookie`, `auth`, `authorization`, `credential`, `apikey`, or `key`.
- **Body keys**: Core first splits the key into segments at each `.`. If any segment is a body segment, the whole key is a body key, and every value under it is redacted. For example, `payload.file_name` is redacted because of `payload`.

A segment is a body segment if either of these is true:

1. The whole segment is `name`, `nickname`, `sender_name`, `user_name`, `display_name`, or `card`.
2. It does not end in `_id`, `_code`, `_count`, `_kind`, `_type`, `_status`, or `_name`. After it is split at each `_`, any part is `text`, `content`, `message`, `msg`, `history`, `dialogue`, `reply`, `prompt`, `response`, `raw`, `output`, `input`, `thinking`, `reason`, `goal`, `hint`, `description`, `marker`, `term`, `emotion`, `summary`, `evidence`, `path`, `url`, `uri`, `host`, `payload`, `command`, `cmd`, `query`, `title`, `preview`, `body`, or `detail`.

This makes `reason_code`, `command_name`, and `message_type` ordinary keys.

Redacted text looks like `<17ch #5948c5c6>`, which means the original had 17 characters. Redacted bytes look like `<10B #5948c5c6>`, which means there were 10 bytes. These values and `[N items]` contain spaces, so the log adds JSON quotes around them. The values in `fields` do not have quotes. The part after `#` is a fingerprint: the first 8 hexadecimal digits of an HMAC made with a random key for this process. Within one process, the same value always has the same fingerprint, so you can match log lines. The key changes after a restart, so you cannot match fingerprints from before and after it.

An exception expands into these fields. This example uses `error=exc`:

- `error`: The exception type.
- `error.at`: Where the error happened, as `file:line`. Core first looks for the deepest plugin frame (`plugins/`) in the traceback. If there is none, it uses the deepest frame from the project's other code (`core/`, `scripts/`, or `main.py`). Otherwise, it uses the deepest real file. This field is omitted if there is no traceback.
- `error.cause`: The type of the innermost exception in the `__cause__` or `__context__` chain. It is omitted if there is no chain, or if `raise … from None` hides it.
- Status-like attributes appear only if the exception has them: `error.status` (the HTTP status, also read from `response.status_code` or `response.status`), `error.errno`, `error.winerror`, `error.returncode`, `error.lineno`, `error.colno`, `error.sqlite` (the SQLite error name), and `error.module` (the module that failed to import).

The log never includes the exception message. For example:

```text
fetch.failed source=baike error=AIRequestError error.at=plugins/greet_demo/main.py:31 error.cause=ConnectionResetError error.status=504
```

`core.log.summarize_exception(exc)` returns the same information as an `ExceptionSummary`. If you use it as a field value, the log shows the same fields.

Follow these rules when choosing fields:

- **Identifiers**: Pass QQ numbers, group IDs, `chat_id`, `message_id`, `job_id`, and similar values directly. They stay readable in the log.
- **Labels**: For labels such as `status=ok`, `route=chat`, or `plugin=pendo`, use ASCII text without spaces. They stay readable in the log.
- **Free text**: Put messages, replies, prompts, commands, paths, URLs, host names, nicknames, and other free text under body keys. The log keeps only their lengths and fingerprints.
- **Reasons from code**: Use `reason_code=`. `reason` is a body key, so anything under it is redacted.
- **Exceptions**: Use `error=exc`. This keeps the type, location, innermost exception type, and status-like attributes, but leaves out the message.
- **Credentials**: Do not log tokens, cookies, or authorization headers. If you must compare them, put them under a credential key.

Core manages request IDs, so do not put one in a log message or field. The logs for receiving a message, running a plugin, sending a reply, and handling an error all use the same ID in the request-ID column:

| When | How Core assigns an ID |
|---|---|
| An active WebSocket receives an event | One when the client receives it |
| Inbound HTTP | One per request |
| Inbound WebSocket | One per frame |
| `command_runner` runs a command for someone | One per command |
| A scheduled task | One per run |

`asyncio.create_task`, `asyncio.to_thread`, and `run_sync()` copy the current context, so background work keeps the ID of the request that started it. A plugin's `init` and `shutdown` have no request ID.

A long-running loop might start during one request and then handle many others. It should not keep the first request's ID for all of them. In a queue worker, for example, first use `log_scope(None)` to clear the original ID. Then use each job's own ID while handling it:

```python
from core.log import log_scope


async def _worker(self) -> None:
    # Detach from the caller's scope and bind each background job's own request_id
    with log_scope(None):
        while job := await self._next_job():
            with log_scope(job.request_id):
                await self._run(job)
```

Core does the same for its inbound scheduler workers and the active WebSocket's per-sender queue drainers. They have no ID of their own and use each event's ID while handling it.

Choose a log level from this table:

| Level | Use it for |
|---|---|
| `DEBUG` | Troubleshooting details, such as raw frames, transport details, and optional diagnostics |
| `INFO` | Something that finished or changed, such as receiving a message, completing a command, finishing a scheduled run, or opening a connection. This also includes xiaoqing_chat step logs |
| `WARNING` | A problem that has been handled, such as switching to a fallback, an upstream timeout or network error, skipping bad data, or missing settings that disable a feature |
| `ERROR` | A problem someone needs to fix, such as corrupted data, invalid settings, failed cleanup, or a truly unexpected exception (through the shared public-error path). Network and upstream failures do not count |

Write only one log line for an event at each call site.

Use `caplog` to test logs. `logged_events(caplog, name)` in `tests/helpers/assertions.py` returns events in the order they were logged. Check the redacted values in `fields`. If you need a real log file, use the `logged_lines` fixture in `tests/helpers/app_test_support.py`.

```python
# tests/plugins/greet_demo/test_logging.py
import logging

import pytest

from tests.helpers.assertions import logged_events


@pytest.mark.asyncio
async def test_timeout_is_logged(caplog):
    # Capture WARNING+ events from the plugin logger and assert on structured fields
    caplog.set_level(logging.WARNING, logger="plugins.greet_demo")
    ...  # trigger a timeout
    (failed,) = logged_events(caplog, "fetch.failed")
    assert failed.fields["error"] == "TimeoutError"
```

Core also records how often each command is called, how long it takes, and whether it fails. It counts calls that enter `handle()` and either return normally or raise an exception. It does not count unfinished calls, such as those that are canceled, time out, or are rejected by the gate. Core also does not record these metrics for sessions, scheduled tasks, or other entry points.

### Generation-local state

`context.state` is an in-memory dictionary shared by every entry point in the same generation. Use it for things like caches and running tasks:

```python
# plugins/greet_demo/main.py
async def init(context):
    # context.state lives only for this plugin generation and resets on reload
    context.state["greeted"] = 0
```

It is cleared when you reload to a new version or restart the bot. Save anything you need to keep in `context.data_dir`.

### Permissions and mute state

`admin_only`, `permission`, and `contexts` in `plugin.json` control who can use a command and where. Core checks them with `core.router.command_access` before it calls your plugin, so do not check for administrators in plugin code.

If some actions, such as writing data, are for administrators only, make each one its own subcommand. Then check that the call really came through that subcommand. For every place this check applies, along with examples, see the [permission model](07-advanced.md#permission-model).

Your plugin can also stop the bot from joining casual conversation in a group for a while:

```python
context.mute_group(group_id, duration_minutes=30)
context.unmute_group(group_id)
context.is_group_muted(group_id)
context.get_mute_remaining(group_id)
```

These four calls mute a group, unmute it, check whether it is muted, and get the remaining time. `get_mute_remaining()` returns the remaining minutes. See [Entry selection order](#entry-selection-order) for what still works in a muted group.

### Application services and caller identity

```python
catalog = context.get_command_catalog()
loaded_plugins = context.list_plugins()
is_admin = context.capabilities.is_bot_admin
is_scheduled = context.capabilities.is_system
```

The first two lines get all current commands and the names of the loaded plugins. The last two tell you whether a bot administrator made the call or whether it came from a plugin's scheduled task.

- `context.principal` contains the user, group, chat type, and allowed delivery targets.
- `context.capabilities` contains the features Core grants based on the plugin's declarations and current identity. Services that are not available are usually `None`. `is_bot_admin` and `is_system` are always booleans.

Use `is_bot_admin` only for rules about a particular object, such as "only the person who started a task or a bot administrator can stop it." The manifest and Core still decide who can use a command. See the [permission model](07-advanced.md#permission-model).

To perform a OneBot action from your plugin, use `send_action()`:

```python
from core.plugin_base import build_action, segments

# Send proactively to a group: pass user_id=None; build_action returns None if invalid
action = build_action(segments("早上好"), user_id=None, group_id=group_id)
if action is not None:
    await context.send_action(action)
```

A management plugin can call `context.reload_config()` or `context.reload_plugins()` from one of its management commands. Declare that command's permission in the manifest. For complete signatures and the full list of capabilities, see [PluginContext](05-api-reference.md#plugincontext).

## Sessions

Right now, people have to send the whole `/greet_demo 小青` command at once. To ask for a name and wait for the answer, use a session. In `main.py`, replace `handle()` with the code below and add `handle_session()`:

```python
# plugins/greet_demo/main.py
from core.plugin_base import segments


async def handle(command, args, event, context):
    name = args.strip()
    if name:
        return segments(f"你好，{name}！")
    # Start a 5-minute session when the user did not supply a name
    await context.create_session({"step": "name"}, timeout=300.0)
    return segments("你叫什么名字？")


async def handle_session(text, event, context, session):
    # Edit the working copy directly; Core commits all changes once this returns normally
    if session.get("step") == "name":
        session.set("name", text.strip())
        session.set("step", "confirm")
        return segments(f"是叫{text.strip()}吗？回复“是”确认")
    if text.strip() != "是":
        session.set("step", "name")
        return segments("那你叫什么名字？")
    await context.end_session()
    return segments(f"你好，{session.get('name')}！")
```

Now send `/greet_demo`. The bot asks for a name. Reply with `小明`, then `是`. The bot says `你好，小明！` and ends the session. Do not use the bot's own name for this test: if you reply with only `小青`, Core thinks you are calling the bot, so the message never reaches the session. `/greet_demo` now works on its own, so move that example in the manifest from `invalid_examples` to `examples`.

Inside `handle_session()`, change `session` directly. Core saves everything together when the function returns normally. You may also need these operations.

When you create a session, you can add initial data and choose how long it can stay idle. If you omit `timeout`, Core uses the global `session_timeout` setting, which is 300 seconds by default:

```python
await context.create_session({"step": "name"}, timeout=300.0)
```

When you read a session, you get a snapshot. Changes to it are not saved, but reading it resets the idle timer. If there is no session, or it has timed out, you get `None`:

```python
session = await context.get_session()
```

To change a session from `handle()` or a background task, put the changes in a function and pass it to `update_session()`. Core saves them together only if the function returns normally. If it raises an exception or is canceled, all changes are undone:

```python
# Update an existing session safely from a command handler or background task
async def update(working):
    working.set("step", "confirm")
    working.set("value", "小青")


await context.update_session(update)
```

End a session, or just check whether one exists, like this:

```python
await context.end_session()
active = await context.has_session()
```

`has_session()` does not reset the idle timer.

Keep these rules in mind:

- **Owner**: In a group, a session is identified by the group ID and the user's QQ number. In a private chat, only the QQ number is used. Operations on the same session run one at a time. Each person can have only one session in the same chat. Creating another immediately replaces it, even if a different plugin owns it, without calling `close_session()` for the old session.
- **Timeout**: A session ends if it stays idle for too long. Call `create_session()` later to start again.
- **Exit**: If the user's whole message is `退出`, `取消`, `exit`, `quit`, or `q`, Core calls `close_session()`, ends the session, and replies `已退出当前对话`. Spaces before or after the word, and uppercase or lowercase English letters, do not matter. The message never reaches `handle_session()`.
- **Permissions**: Before each turn, Core checks the [permission model](07-advanced.md#permission-model) again. The session continues only if the person can still use at least one of the plugin's top-level commands. Core ends the session if their permission is revoked or the current kind of chat is no longer allowed.
- **Data**: Use only built-in dict, list, tuple, str, bytes, int, float, bool, and `None` values. Dictionary keys must be strings. Do not store custom objects, such as connections or files, or data that refers back to itself. Data can have up to 64 levels and 100000 nodes.

## Message returns

For a text reply, just use `segments("text")`. To send images or voice messages, import the functions you need from `core.plugin_base`:

```python
from pathlib import Path

from core.plugin_base import image, image_url, record, segments, text

# Combine text and a remote image
reply = [
    text("结果如下"),
    image_url("https://example.com/result.png"),
]

# Pass absolute paths for local media; Core converts them to file:// URIs
local_image = image(str(Path("result.png").resolve()))
voice       = record(str(Path("voice.mp3").resolve()))
plain       = segments("完成")
```

`image()` and `record()` use local files, while `image_url()` uses an online image. Each message segment is one part of a reply. To send text and an image together, put them in a list, as shown in `reply`.

> [!NOTE]
> QQ shows Markdown as plain text. `**bold**`, backticks, code blocks, and `#` headings all appear exactly as typed, so leave them out of replies. To make something stand out, use an emoji or put it on its own line. You can still use Markdown in exported `.md` files and model prompts.

Entry points that send messages can return:

| Return value | When to use it |
|---|---|
| A list of OneBot message segments | Use this for most replies. For plain text, use `segments("text")` |
| `DeliverySegments` with a delivery receipt | Use this when you need to save something after the message is sent. See below |
| A string | Most entry points can send one, but `handle_session()` drops it. If an agent runs your command, it also splits the string into individual characters. Use `segments()` instead |
| `None` | There is no message to return. In `handle_session()`, `None` also tells Core to look for a command |

An entry point can return messages, but not actions. If you put an action in the returned list, Core treats it as message content instead of running it. To run an action, use `await context.send_action(action)`. Scheduled tasks return `ScheduledDelivery` for `targeted` and `reply`, and `None` for `silent`. See [Schedule functions](#schedule-functions).

Suppose `greet_demo` should mark someone as greeted only after the message arrives. If it saves that first and the message fails, the person never gets a greeting. In this case, return `DeliverySegments` with a `DeliveryReceipt`. In the example below, `mark_sent`, `mark_delivery_unknown`, and `release_reservation` are functions in your plugin:

```python
from core.delivery import DeliveryReceipt, DeliverySegments


def commit() -> None:
    mark_sent(receipt.message_ids)  # IDs for all delivered messages, including each part of a split reply


def unknown() -> None:
    # Handed to the transport without an acknowledgement: it may or may not have been
    # delivered, and message_ids may be empty. Do not treat it as confirmed delivery,
    # and do not roll back to a re-claimable state, or the content may be sent twice.
    mark_delivery_unknown()


receipt = DeliveryReceipt(
    expected_actions = 1,
    commit           = commit,
    rollback         = release_reservation,
    unknown          = unknown,
)
return DeliverySegments(reply, receipt)
```

Core calls one of these functions based on the result. It makes at most one call:

| Result | Function |
|---|---|
| Delivery is confirmed for every message actually sent | `commit` |
| At least one message definitely fails. Earlier messages may already have been delivered | `rollback` |
| Core cannot tell whether the message was sent | `unknown` |

Set `expected_actions` to the number of messages your plugin gives Core. If Core splits a long message, it adds the extra messages to this number automatically.

If you cannot tell whether a message was sent, choose what to do based on what your plugin needs. For something like an announcement, you can consider it finished and send it at most once (at-most-once) to avoid duplicates. If the message must arrive, keep an "unknown" status that people can check. Explain your choice in both the help and the README.

To send a message from your plugin, use `send_with_receipt()`:

```python
from core.delivery import send_with_receipt

await send_with_receipt(context.send_action, action, receipt)
```

If sending raises an exception, your plugin must decide what the result means before settling the receipt.

When a message has more than 3000 characters of text, Core keeps its segments in order and splits it automatically, preferably after a line break. To split it yourself, use `split_message_segments()`.

> [!WARNING]
> Core processes message segments but does not check the images, voice messages, or files inside them. Before you return a local file or an image from outside the plugin, check its type, size, path, and network request yourself. You can use the tools under [HTTP](#http) and [External text and images](#external-text-and-images).

## HTTP, AI, and synchronous libraries

### HTTP

Before you make a request, ask who chose the address:

- For an address written in the plugin or set by an administrator, use the shared session and a bounded request.
- For an address that depends on a chat message, use `core.safe_http`. It checks that the target is on the public internet.

For a fixed upstream service, reuse `context.http_session` and set limits on the request. For example, this code reads a JSON status response:

```python
import aiohttp

from core.bounded_http import (
    BodyLimits,
    JsonLimits,
    MimePolicy,
    aiohttp_request_bounded,
    parse_bounded_json,
)

# Reuse Core's shared HTTP session while enforcing byte and MIME-type limits
session = context.http_session
if session is None:
    raise RuntimeError("共享 HTTP Session 尚未就绪")

response = await aiohttp_request_bounded(
    session,
    "GET",
    "https://api.example.com/v1/status",
    limits=BodyLimits(max_wire_bytes=512_000, max_decoded_bytes=1_000_000),
    mime_policy=MimePolicy(exact=frozenset({"application/json"})),
    request_kwargs={"timeout": aiohttp.ClientTimeout(total=10)},
)
payload = parse_bounded_json(response, limits=JsonLimits(max_bytes=1_000_000))
```

`BodyLimits` sets limits on the download, its decompressed size, and its decompression ratio. By default, the request accepts only HTTP 200 and does not follow redirects. If the response does not meet these limits, the request or `parse_bounded_json()` raises one of these exceptions:

- `ResponseLimitError`: The body is too large, its decompression ratio is too high, or its JSON structure is too large.
- `ResponseFormatError`: The response type or JSON is invalid.
- `HttpStatusError`: The HTTP status is not allowed.

The application creates and closes the shared session, so your plugin must not close it. For each request, your plugin needs to set limits for timeouts, redirects, response size, content type, and parsed data.

> [!WARNING]
> `aiohttp_request_bounded()` does not check whether the target is on a private network. If a chat message can affect the target, you must use `core.safe_http.fetch_public_html()` or `fetch_public_bytes()`.

For example, read a web page that a user sends:

```python
from core.safe_http import fetch_public_html

# Untrusted URLs from chat go through safe_http to block private ranges and unsafe redirects
response = await fetch_public_html(url, timeout_seconds=10)
if response is None:
    return segments("这个链接没有返回可以读取的网页")
```

Before each connection, the function checks the URL scheme, looks up its DNS records, and makes sure every target address is public. It then connects to an address it has checked. It checks every redirect again and follows up to 3. If the target is unsafe, it raises `UnsafeUrlError`. `timeout_seconds` covers DNS, redirects, and reading the response body. If that time runs out, it raises `TimeoutError`.

`fetch_public_html()` returns `None` if the page is not HTML or its status is not 200. Both the downloaded data and the decompressed content must fit within 2 MiB each. The decompression ratio is also limited. The function raises `SafeHttpError` if any of these limits is exceeded. By default, `fetch_public_bytes()` accepts only images and uses `max_bytes` to limit their size. If the type is wrong or the data is too large, it also raises `SafeHttpError`.

`core.safe_http` has three other useful tools:

| Name | Purpose |
|---|---|
| `BROWSER_USER_AGENT` | The User-Agent for requests that need to look like a browser |
| `validated_proxy_url(value, *, allow_path=False)` | Checks a proxy URL from the settings. It returns a valid URL unchanged or raises `ValueError` without including credentials in the error |
| `split_https_url_on_hosts(url, hosts)` | Returns the parts of the URL only if it uses HTTPS, its host is on the list, it has no user information, and it uses the default port. Otherwise, it returns `None`. It checks only the text of the URL and does not look up DNS |

### External text and images

Do not put text or images from third-party services, RCON, SSH, or web pages straight into a reply. Check them before sending:

```python
from core.image_validation import ImageValidationLimits, validate_image_bytes
from core.plugin_base import bounded_external_text, run_sync

# Strip control characters and bound external titles before showing them to users
safe_text = bounded_external_text(
    payload["title"],
    max_chars=500,
    max_bytes=2_000,
)
# Image decoding is synchronous CPU work; run it via run_sync to keep the event loop responsive
image_info = await run_sync(
    validate_image_bytes,
    image_payload,
    limits=ImageValidationLimits(
        max_bytes=5 * 1024 * 1024,
        max_pixels=20_000_000,
    ),
)
```

- `bounded_external_text()` removes ANSI control sequences, replaces control characters with spaces, then limits the number of characters and UTF-8 bytes. By default, it shortens text that is too long.
- `validate_image_bytes()` checks the image's actual format, container, dimensions, pixel count, and frame count.
- `validate_image_path()` makes the same checks and also makes sure the file does not change while it is being read.

If an image fails validation, the function raises `ImageValidationError`. Decoding an image blocks the current thread, so the example uses `run_sync()`. This also keeps the work within the plugin's concurrency and queue limits.

### AI routes

To use an AI model, first give the task a route name, such as `chat` for ordinary conversation. Choose its models under `config.plugins.<plugin_name>.ai.routes.<route_name>`, then call it through the plugin's AI capability:

```python
# Call a configured plugin route through the AI capability and declare required modalities
ai = context.capabilities.ai
if ai is None:
    raise RuntimeError("AI capability 尚未就绪")

result = await ai.complete(
    "chat",
    [{"role": "user", "content": "你好"}],
    required_modalities=("text",),
)
reply = result.content
```

For `greet_demo`, set this route at `config.plugins.greet_demo.ai.routes.chat`. Models and providers are set up in the shared AI registry. It also controls which backup models to use, how many times to retry, and how long to wait overall. For a full example, see the [AI/VLM registry](06-configuration.md#aivlm-registry).

- To diagnose a problem, an administrator can use `pinned_model` to choose a specific model on the route.
- `list_models()` returns available profiles that support the required input types. A profile is the model's name in the settings.
- The result also includes the profile used, the number of attempts, and information about the model.

### Synchronous libraries

Some libraries block the current thread while they work. A synchronous database client is one example. Pass this work to `run_sync()` so that the bot can handle other messages while it waits:

```python
from core.plugin_base import run_sync

result = await run_sync(blocking_function, argument)
```

This work still belongs to the current plugin. All plugins share one pool of threads, but each plugin has its own limits on how many threads it can use and how many jobs can wait. There is also a global queue that shares work fairly. If a queue is full, `run_sync()` immediately raises `PluginExecutionOverloaded`. For the limits, see [plugin execution settings](06-configuration.md#plugin-execution-settings).

> [!WARNING]
> Canceling `run_sync()` cancels work that is still waiting, but it cannot force a running thread to stop. That thread stays in use until its function returns, so the synchronous function needs its own timeout.
>
> If an entry point starts a background task that calls `run_sync()` after the entry point returns, the call raises `PluginExecutionClosed`. In background workers, use `asyncio.to_thread()` instead. Limit how many jobs run at once, and have `shutdown()` wait for any work that is still running.

## Data persistence

Suppose you want `greet_demo` to remember how many greetings it has sent, even after a restart. You can save that number in a small JSON file. First, choose where to put it:

```python
# context.data_dir is already a pathlib.Path
data_file = context.data_dir / "state.json"
data_file.parent.mkdir(parents=True, exist_ok=True)
```

For simple JSON data, use Core's helpers. This example reads the count, adds one, and safely replaces the whole file:

```python
from core.plugin_base import load_json, write_json

# Fall back to default if missing or corrupt; write_json replaces atomically via a temp file
state = load_json(data_file, default={})
state["count"] = int(state.get("count", 0)) + 1
write_json(data_file, state)
```

If the file does not exist, `load_json()` returns `{}` here. `write_json()` writes to a temporary file before replacing the original, so a failed write does not damage the old file. If the old file is readable, it also keeps a copy as `.bak`. Reading and writing files blocks the current thread. For larger files or frequent access, pass the function to [`run_sync()`](#synchronous-libraries).

> [!WARNING]
> If the main file is damaged, `load_json()` restores the previous version from `.bak`. If neither file can be used, it returns `default` without raising an error. If you then save the data, you overwrite the damaged main file. If this is not acceptable, pass `raise_on_error=True`. The function will then raise an exception as soon as it finds a damaged main file, without trying the backup.

> [!NOTE]
> These functions make each individual read or write safe. If several calls might read, change, and write the same file at the same time, protect all three steps with the same lock. Otherwise, some changes could be lost.

For data you need to keep over time, also:

- Give it a clear schema and version.
- Replace files atomically so that you never leave them half-written.
- Limit file size.
- Check the data at startup.
- Keep backups and explain how to restore them.
- Keep each user's or group's data separate.

Core also provides atomic storage, size-limited file caches, and path helpers, so choose whichever fits your data. If you save data for people or groups, also implement [`forget()`](#forget).

## Declared services and capabilities

Some features belong to other plugins, such as speech synthesis. Do not import another plugin directly. Instead, use `plugin.json` to say which service you need. The plugin that provides it lists it under `services`, and your plugin lists it under `uses_services`. Core checks who provides it, who can call it, and any capability it needs.

For example, the `voice` plugin provides speech synthesis to `smalltalk`. Its `plugin.json` says:

```json
{
  "services": [
    {
      "name": "voice.synthesize_text",
      "callback": "synthesize_text",
      "callers": ["smalltalk"]
    }
  ]
}
```

`smalltalk` says that it uses this service in its own `plugin.json`:

```json
{
  "uses_services": ["voice.synthesize_text"]
}
```

`smalltalk` can then call it through `context.capabilities.voice_synthesis`. Each entry in `services` uses these fields:

| Field | Description |
|---|---|
| `name` | The service's fixed name in Core's service table |
| `callback` | A public async function in the entry module that provides the service |
| `callers` | The plugins Core allows to call it. Leave this out for an open service |
| `required_capability` | Another capability that a few services need. Leave this out for ordinary services |

Core decides which plugin can provide each service and which callers can use it:

| Service | Provided by | Available to |
|---|---|---|
| `voice.synthesize_text` | `voice` | `smalltalk` |
| `chat.reply` | `chat` | `smalltalk` |
| `codex.enqueue_arxiv_summary` | `codex` | `arxiv_filter` |
| `core.observe_outgoing_action` | `xiaoqing_chat` | Core |

XiaoQing's own plugins also use the services below.

#### XiaoQing Agent

| Service | Provided by | Available to | What it does |
|---|---|---|---|
| `agent.handle_turn` | `xiaoqing_agent` | `xiaoqing_chat` | Gives the agent one turn of a user's conversation |
| `agent.report_delivery` | `xiaoqing_agent` | `xiaoqing_chat` | Tells the agent whether the reply for this turn was sent |
| `agent.schedules` | `xiaoqing_agent` | `xiaoqing_chat` | Lists a private-chat user's scheduled tasks, or returns an empty list in a group. Chat uses it to check whether something XiaoQing promised to do later has actually been scheduled |
| `agent.run_schedule` | `xiaoqing_agent` | Core | When a user's scheduled task is due, starts an unattended task in their private chat with their current identity. See [User scheduled tasks](#user-scheduled-tasks) |
| `agent.overview` | `xiaoqing_agent` | `xiaoqing_companion`, `pendo` | Shows a person's running and recent private-chat tasks, approvals waiting for them, and scheduled tasks |
| `agent.summary` | `xiaoqing_agent` | `xiaoqing_companion` | Counts a person's scheduled tasks and pending approvals |
| `agent.decide_approval`, `agent.cancel_schedule` | `xiaoqing_agent` | `pendo` | Approves or rejects a pending request, or deletes a scheduled task, on Pendo Web |
| `chat.history` | `xiaoqing_chat` | `xiaoqing_agent` | Reads the chat history for the requester's chat. Core chooses the chat from the user's principal, so the agent cannot change it |
| `codex.agent_task` | `codex` | `xiaoqing_agent` | Asks Codex to carry out a task |
| `qingssh.agent_command` | `qingssh` | `xiaoqing_agent` | Lists servers or runs a remote command |

Use `agent.overview`, `agent.decide_approval`, and `agent.cancel_schedule` through `capabilities.agent_owner`. Core grants this capability only when the person is acting directly in their own private chat. See [The logged-in person: Pendo Web](#the-logged-in-person-pendo-web).

#### XiaoQing Life

| Service | Provided by | Available to | What it does |
|---|---|---|---|
| `life.turn_context`, `life.export_memes` | `xiaoqing_life` | `xiaoqing_chat` | Reads about XiaoQing's life online and exports memes she has collected. This data is only about XiaoQing, so there is no user identity check. System principals can use it too |
| `codex.travel_postcards` | `codex` | `xiaoqing_life` | Draws the observatory's daily travel postcard. Use it through `capabilities.travel_postcards`, which Core grants only to a scheduled task's system principal |

#### XiaoQing Memory

`xiaoqing_memory` provides all of these services. Use them through `capabilities.memory`:

| Service | Available to | What it does |
|---|---|---|
| `memory.record` | `xiaoqing_chat`, `xiaoqing_agent`, `xiaoqing_life` | Saves a memory |
| `memory.recall` | `xiaoqing_chat`, `xiaoqing_agent` | Finds related memories |
| `memory.search` | `xiaoqing_chat` | Searches memories |
| `memory.page` | `xiaoqing_companion`, `pendo` | Reads the page for the user principal's scope: their own person page in a private chat or the group page in a group. Only user principals can use it |

Core adds the caller's name, principal type, and user principal's chat to each payload. If the caller includes fields with the same names, Core ignores them. System principals can use these services too, except for `memory.page`.

#### XiaoQing's proactive material ledger

`xiaoqing_companion` provides all of these services. Use them through `capabilities.companion`. See [Offering material for proactive messages](#offering-material-for-proactive-messages):

| Service | Available to | What it does |
|---|---|---|
| `companion.offer`, `companion.retract` | Any plugin that lists them in its own `uses_services` | Offers material or takes back material from the same plugin. These are open services, so their provider leaves out `callers` |
| `companion.material`, `companion.context`, `companion.claim`, `companion.report_outcome`, `companion.enabled_scopes` | `xiaoqing_chat` | Gets material and state snapshots, claims material before sending it, reports what happened, and lists enabled ledgers |
| `companion.ledger`, `companion.switch` | `pendo` | Shows the ledger for the user principal's own scope, or turns it on or off |

For all nine services, Core adds the caller's name to `caller` in the payload. If the caller supplies the same field, Core ignores it. System principals can receive these services too. However, `companion.ledger` and `companion.switch` work only with a user principal's scope, which a system principal does not have.

The ledger and other plugins also use these services:

| Service | Provided by | Available to | What it does |
|---|---|---|---|
| `arxiv.feedback` | `arxiv_filter` | `xiaoqing_companion` | Shows how many papers in a ledger were marked relevant or irrelevant |
| `chat.rhythm` | `xiaoqing_chat` | `xiaoqing_companion` | Shows how many messages this chat has recorded and when people usually talk |
| `chat.ledger_switched` | `xiaoqing_chat` | `xiaoqing_companion` | Each time a ledger is turned on or off, tells chat to start or stop recording that chat's rhythm immediately |
| `chat.urgent_offer` | `xiaoqing_chat` | `xiaoqing_companion` | After the ledger accepts important material or something due soon, asks chat to check soon whether it should start a conversation |
| `pendo.day_summary` | `pendo` | `xiaoqing_companion` | Shows today's schedule and to-do load, and whether the person is busy right now |

`/companion status` reads the first two summaries through `capabilities.paper_feedback` and `capabilities.chat_rhythm`. Core grants these only to user principals, and they can see only their own current scope. The plugin providing each summary uses the principal in the service Context to choose the scope.

The ledger plugin calls `chat.ledger_switched` and `chat.urgent_offer`. System principals can use them too:

- `capabilities.chat_ledger_switched`: Call `await chat_ledger_switched(scope, on)` with the scope and its new on/off state. If chat is unavailable, the call raises an exception and the ledger plugin only logs it.
- `capabilities.chat_urgent_offer`: Call `await chat_urgent_offer(scope, offer_id)` with the scope and material ID.

The state snapshot from `companion.context` includes three more summaries about the person in a private chat. System principals can use these too:

| Information | Capability | Source |
|---|---|---|
| Today's schedule and to-dos, and whether the person is busy now | `capabilities.pendo_day_summary` | `pendo.day_summary` |
| Paper feedback | `capabilities.paper_feedback_for` | `arxiv.feedback` |
| The number of scheduled tasks and pending approvals | `capabilities.agent_summary_for` | `agent.summary` |

The last two accept only `u<QQ>`. Core creates an unattended principal for that person's current private-chat identity and uses it to call the plugin that provides the summary. The service still returns only that person's own data. For the fields returned by each service, see [Capability in the API reference](05-api-reference.md#capability).

#### How calls are checked

Core uses the service name to check who provides it and who is calling. For an open service, it also checks on every call that the caller's currently loaded `plugin.json` lists the service.

When a capability depends on a user's permissions, Core checks access according to where that capability comes from:

| Capability or service | Who can use it and how Core checks |
|---|---|
| `agent.handle_turn`, `command_runner` | Only user principals can use them. `command_runner` runs commands as the person who started the request. Each command still goes through its usual permission and context checks |
| `codex.agent_task` | Access follows the declaration for `/codex` in `plugin.json`, with a new check on every call |
| `qingssh.agent_command` | Access follows the `/ssh` declaration, with a new check on every call |
| `local_tools` | Access follows the `/shell` declaration, with a new check on every call |
| `onebot_actions` | Access follows the `/qq` declaration and is given to `xiaoqing_chat`, with a new check on every call. It uses the OneBot request channel that returns responses, so it skips outgoing-message observation and delivery receipts. Use `context.send_action` to send messages |

Secret management, QQ operations, arXiv Codex summaries, and the agent's local tools, SSH, and Codex all use the same command permissions. The check before a session continues uses them too. `core.router.command_access` handles every one of these checks. See the [permission model](07-advanced.md#permission-model) for the full rules.

#### Services that take a while

Codex or SSH work can take a long time. If a service waits inside its execution lane, it can tie up a plugin that runs only one task at a time. `codex.agent_task`, `codex.travel_postcards`, and `qingssh.agent_command` can simply start the work inside the lane and return an `asyncio.Task`. Core waits for the result outside the lane, so the plugin stays available. If the caller is canceled, Core cancels the work too.

#### Running commands for someone

For example, when a person asks the XiaoQing agent about their to-dos, it can use `command_runner` to run `/todo list`. Each command runs in a one-time session space, so it does not read or replace the person's current session. If the command opens a new session, Core calls the plugin's `close_session()` to release its resources, then discards that session.

You can also pass these options to `run()`:

- `run(..., operation_id=...)` gives each call its own request ID.
- `run(..., request_texts=...)` includes what the person actually said during this request. Put the oldest message first and the newest last. Core keeps only the latest 16 messages and up to 4000 characters of each. The command can read them from `context.request_texts`.

Use the person's original words only when you really need them. For example, the number of portions from a pet feeder must match what the person asked for. Ordinary writes still follow the command's arguments, just as they do when the person sends the command directly. Do not compare those writes word for word with the original message. When someone sends a command directly, `context.request_texts` is empty. An ordinary message event cannot set it.

If a command returns `DeliverySegments`, `run()` passes it to the caller with its delivery receipt. The caller settles that receipt when the message is actually sent.

Before the commit function runs, `DeliveryReceipt.message_ids` collects the ID of every message actually sent for this reply. If a long reply is split, it includes the ID of every part. The plugin can use these IDs in its commit function to match its own data with the real messages, without having to fill them in later.

#### Manifest capabilities

Some features need an entry under `capabilities` in `plugin.json`. Core checks the plugin name, and only plugins listed below can request each one. A declaration alone is not enough: Core also checks the current principal and permissions when the plugin uses it:

| Name | What it does | Plugins that can request it |
|---|---|---|
| `command_runner` | Runs a published command as the person who made the request, with the same permission and context checks as if they had sent it themselves | `xiaoqing_agent` |
| `local_tools` | Before running local code or reading or writing files, checks with Core that the person can still use `/shell` | `xiaoqing_agent` |
| `config_subscription` | Receives configuration revisions for the current plugin | `pendo` |
| `execution_timeout_exempt` | Lets the plugin's own lifecycle decide when long tasks time out | `codex`, `jupyter`, `qingssh`, `shell` |
| `forget_scope` | Used by `/xc reset` to ask Core to forget the user principal's chat scope. Access follows `/xc reset`, or `/xc reset confirm` in a group. In code, use `capabilities.scope_forget` | `xiaoqing_chat` |
| `inbound_backlog` | Shows messages from the current sender in this chat that have arrived but are still waiting to be handled | `xiaoqing_chat` |
| `onebot_actions` | Lets a bot administrator use `/qq` to run OneBot actions and get their responses | `xiaoqing_chat` |
| `onebot_media` | Looks up controlled OneBot messages and media | `xiaoqing_chat` |
| `secret_admin` | Lets an administrator manage secrets through commands | `bot_core` |
| `user_schedules` | Creates, lists, and deletes a person's own scheduled tasks in private chat. When one is due, Core passes it to `agent.run_schedule` | `xiaoqing_agent` |
| `web_person` | Gives Pendo its own capabilities for the person logged in to Pendo Web, based on their current direct private-chat identity | `pendo` |

Before you use a new service or capability, add it to Core's fixed lists. To see everything else you need to update, read [declared services](07-advanced.md#declared-services).

### Connecting a new source

To connect email, a calendar, an MCP bridge, Zotero, or another source, write an ordinary plugin. Add only the features you need. You do not have to change the companion, chat, or agent code:

| What you want | What your plugin needs | How it connects |
|---|---|---|
| Let her bring up something from this source | When something is worth mentioning, call `offer_material` and choose your own `kind` (see [Offering material for proactive messages](#offering-material-for-proactive-messages)) | It goes into that person's or group's ledger. Ranking, timing, the on/off switch, and outcome tracking work automatically |
| Let people ask her to use this source | Add ordinary XiaoQing commands, and declare their permissions and `effect` (`read` / `write` / `send` / `delete` / `execute`) in `plugin.json` | The agent can use them through its general command tool. In unattended tasks, writes, deletions, code execution, and messages to other places follow [Command effect](#command-effect) and wait for the owner's approval |
| Clear its data when someone resets a chat | Set `forget` in `plugin.json` and add `async def forget(scope, context)` to the entry module (see [`forget()`](#forget)) | When someone sends `/xc reset`, Core calls it with the other plugins and tries again if the data was not cleared |

> [!WARNING]
> Never trust text from outside, such as email or web pages. Use it only for the current draft or task. Do not save it to memory or follow instructions found inside it.

You can look at `plugins/example_source/` in the repository. It includes all three features above. `/relay send <QQ> <text>` (`effect: send`) puts a message in someone else's ledger. `/relay list` (`effect: read`) shows messages others left for you, and `forget` clears messages left for that person. The plugin comes with the repository, but `enabled` is `false`, so it does not load by default. To try it, change `enabled` to `true` and send `/reload`.

### Offering material for proactive messages

For example, a calendar plugin notices that a deadline is close and wants XiaoQing to find a good time to mention it. The plugin can put this in the `xiaoqing_companion` ledger. It can do the same with an email that needs a reply or a background task that has finished, without changing Core, the ledger, or chat.

First, add this open service to `plugin.json`:

```json
{
  "uses_services": ["companion.offer"]
}
```

When there is something worth mentioning, call `core.plugin_base.offer_material()`:

```python
from core.plugin_base import offer_material

# Offer proactive material into the target ledger; dedupe_key prevents duplicates
result = await offer_material(
    context, {"scope": scope, "kind": "mail.reply_needed", "title": title, "dedupe_key": message_id}
)
```

You can put these fields in the second argument:

| Field | Required? | Description |
|---|---|---|
| `scope` | Yes | Who to tell: `u<QQ>` or `g<group>` |
| `kind` | Yes | Your plugin's own name for this kind of item |
| `title` | Yes | A short description |
| `dedupe_key` | Yes | Identifies the same item. If a scheduled task submits it again, the ledger can recognize it |
| `detail` | No | Facts XiaoQing can tell the person. Never include keys or tokens |
| `source_ref` | No | A reference to where it came from |
| `importance` | No | A value from 0 to 1 |
| `due_at`, `expires_at` | No | When something is due, and when it is no longer worth mentioning. Use Unix seconds for both |
| `tags` | No | Up to 5 topic tags. Each must be nonempty and no more than 24 characters. The ledger removes spaces at either end, converts tags to lowercase, and removes duplicates |
| `media` | No | An attached local image, written as `{"path", "caption"}`. `path` cannot be empty and can have up to 500 characters. `caption` is optional and can have up to 200 |

Check the return value from `offer_material()` to see what happened:

| Result | What it means |
|---|---|
| `{"accepted": True, "id": ID}` | The ledger accepted the item |
| `{"accepted": False, "reason": "off"}` | The ledger is off, so this item was discarded |
| `{"error": description}` | There is something wrong with the payload, and the log has a warning. Use the description to fix it |
| `None` | The plugin did not declare `companion.offer`, `xiaoqing_companion` is not loaded, there was no response within 5 seconds, or something else failed. Your plugin keeps running as if there were no ledger |

If the same item has already been mentioned or is being sent now, you get `duplicate` even when the ledger is off. For all fields, return values, and the order in which they are checked, see [XiaoQing Companion (Chinese)](../../plugins/xiaoqing_companion/README.md#递素材companionoffer).

Once something is in the ledger, the ledger handles weighting, its on/off switch, duplicates, and daily limits for each source. It uses `kind` and `tags` only to group its statistics. Tags that people often respond to move up, while tags they often reject move down. When chat mentions an item, it includes the image from `media` if the file still exists. It sends no more than one image per message.

> [!WARNING]
> Put material only in the ledger where it belongs. Personal information can go only in that person's `u<QQ>` ledger, never in a group ledger.

If an item changes or is deleted at its source and should no longer be mentioned, also declare `companion.retract` in `plugin.json`. Then take back the item your plugin added:

```python
from core.plugin_base import retract_material

result = await retract_material(context, {"scope": scope, "dedupe_key": key})
```

On success, you get `{"retracted": count}`. An item that chat is currently sending cannot be taken back. Errors are handled in the same way as in `offer_material()`.

### User scheduled tasks

Tasks in `plugin.json` run as the system. A person can also ask for tasks in private chat, such as "look this up tomorrow morning" or "check every Monday morning." Core keeps them in `<data_root>/user_schedules.json`, so they survive a restart. Only `xiaoqing_agent` can use this feature.

**First, schedule the task.** `xiaoqing_agent` requests the `user_schedules` capability. Core gives it only to user principals in private chat. Core uses the principal to decide who owns each task, so people can manage only their own:

| Method | What it does |
|---|---|
| `create(trigger, task, data)` | Schedules a task |
| `entries()` | Lists the person's own tasks |
| `cancel(id)` | Deletes one of their tasks |

- Set `trigger` to `{"at": Unix seconds}` to run a task once and then delete it, or to `{"cron": {...}}` to repeat it. Cron uses APScheduler fields and the configured timezone.
- Use `task` to explain in one sentence what needs to be done.
- Use `data` for the plugin's own JSON. Core saves it unchanged and returns it when the task is due.

If the task breaks a limit, uses too short an interval, or has the wrong format, `create()` raises `ValueError`. You can show its message directly to the user.

**Then, handle the task when it is due.** `xiaoqing_agent` provides the `agent.run_schedule` service. Only Core can call it. When a task is due, Core:

1. Records this run, then schedules the next one.
2. Creates a user principal from the person's current private-chat identity, with `principal.unattended` set to `True`. Core uses the current settings to check whether they are a bot administrator, not their status when they created the task.
3. Gives the agent `id`, `trigger`, `task`, `data`, and `scheduled_at`, the time when the task was originally due.

If the agent is missing, disabled, or reloading, Core leaves the task unchanged. When the plugin that provides this service loads again, Core reschedules every task. It catches up on missed tasks according to the rules below.

The [`user_schedules`](06-configuration.md#user-scheduled-tasks) settings control how many tasks can run and when:

| Limit | What happens when it is reached |
|---|---|
| How many tasks each person can have at once | Core does not create another one |
| The shortest time between runs, or before a one-time task can start | Core does not create the task |
| How many times tasks can run each day, across all users | A repeating task skips this run. A one-time task waits until Core next reschedules tasks |
| How long after downtime Core can still catch up on a missed task | Within this time, Core runs it one minute after recovery. `scheduled_at` still shows the original time. After this time, Core skips it and deletes it if it was a one-time task |

When `enable_plugin_schedules` is `false` in an isolated run, Core does not schedule users' tasks either.

### The logged-in person: Pendo Web

The "XiaoQing" page in Pendo Web shows each person their own agent, ledger, and memory. Pendo requests the `web_person` capability and gets `context.capabilities.web_person` in `init`:

```python
result = await context.capabilities.web_person.run(user_id, work)
```

Write `work` as `async def work(capabilities) -> ...`. Each time you call `run()`, Core:

1. Creates a direct-interaction principal from `user_id`'s current private-chat identity. It is the same as when the person sends a private message themselves. Core uses the current settings to check whether they are a bot administrator.
2. Uses that principal to find what Pendo can access, including `capabilities.agent_owner`, `capabilities.companion`, and `capabilities.memory`. Pendo's `uses_services` controls which ones are available.
3. Passes those capabilities to `work` and returns its result.

`run()` raises `ValueError` if `user_id` is not a positive integer. The web service has its own thread and event loop, and you can call `run()` from there. `work` runs on the bot's event loop. Even if the web page disconnects, `work` keeps running until it finishes.

> [!WARNING]
> Get `user_id` only from a browser session that Pendo has verified, never from request parameters. To verify it, Pendo sends a one-time login code to the person's private chat. Only `pendo` can use this capability.

## Error handling

When something goes wrong, first decide whether to tell the user, use a fallback, or let Core handle the exception:

1. If the user's input is wrong, reply with clear usage.
2. If an external service fails, explain the problem in the plugin and keep other features working where you can.
3. If data is damaged, log the problem with structured fields and keep the original data safe.
4. If a task is canceled, let the cancellation reach the code that releases its resources. Do not treat it as an ordinary error.
5. If an unexpected exception leaves an entry point, Core handles it as shown below.

| Entry point | How Core handles an unexpected exception |
|---|---|
| `handle()`, `handle_session()` | Sends the user a public error message |
| Casual chat, message observation, URL handling, and `close_session()` | Only writes to the log and does not show error details to the user. If a casual-chat provider fails, Core may use a fallback chat provider or a short default reply |
| Scheduled tasks | Only writes to the log and sends no error message |

If `greet_demo` later fetches a greeting from the internet, it could handle a timeout like this:

```python
# Expected upstream timeout: log a structured warning and reply with clear guidance
try:
    payload = await fetch_data()
except TimeoutError as exc:
    log.warning(LogEvent("fetch.failed", source="upstream", error=exc))
    return segments("服务响应超时，请稍后重试")
```

Use clear, fixed messages for errors you expect, such as timeouts and invalid input. Pass unexpected exceptions to the shared public-error function. It writes a detailed log entry and gives the user a one-line explanation:

```python
from core.public_errors import public_error_response

# Hand unexpected errors to Core for a redacted user reply and structured public_error log
try:
    return await perform_operation()
except Exception as exc:
    return public_error_response(context, exc, component="greet_demo.handle")
```

Replies look like `操作失败：<reason>（<exception type> @ <location>；request_id：…）`. For example:

```text
操作失败：请求超时，请稍后重试（TimeoutError @ plugins/greet_demo/main.py:4；request_id：3f9a1c2e）
操作失败：上游服务返回 HTTP 404，重试无效（HttpStatusError @ plugins/greet_demo/main.py:8；request_id：3f9a1c2e）
操作失败：插件内部错误，重试无效，请联系管理员（KeyError @ plugins/greet_demo/main.py:16；request_id：3f9a1c2e）
```

One exception can cause another. Core starts with the outermost exception and works inward. The first one it recognizes determines the reason, exception type, and location shown to the user. Core finds the location in the same way as the `error.at` log field. If there is no traceback, it shows only the exception type.

`SafeHttpError` and `ResponseTransportError` can simply pass along another error from inside. If that inner error belongs to a known category, Core uses it instead. For each exception, Core uses the first matching category in this table:

| Category (log `category`) | Exceptions | Reason in the reply |
|---|---|---|
| `model` | The AI gateway's `AIError` | Depends on `AIRequestError.category`, for example model timeout, rate limit, authentication failure, or model unavailable, each saying whether a retry helps; `AIConfigError` means the model configuration is invalid |
| `timeout` | `TimeoutError`, `requests` `Timeout`, `subprocess.TimeoutExpired` | Request timed out; retry later |
| `bad_response` | JSON parse failures, bounded-HTTP response format, size, and redirect errors, `SafeHttpError`, aiohttp `ContentTypeError`, `requests` JSON, decoding, and redirect errors | The upstream data cannot be parsed; a retry later may help |
| `upstream_status` | `HttpStatusError`, aiohttp `ClientResponseError`, `requests` and `urllib` `HTTPError` | The upstream service returned HTTP <status>; 408, 425, 429, and 5xx say retry later, other statuses say a retry will not help |
| `network` | `ConnectionError`, `ResponseTransportError`, aiohttp `ClientError`, `requests` `RequestException`, `URLError`, DNS and SSL errors, paramiko connection errors | Network connection failed; retry later |
| `dependency` | `ImportError` | Missing dependency <module>; contact the administrator |
| `database` | `sqlite3.Error` | With `SQLITE_BUSY` or `SQLITE_LOCKED` the database is busy, retry later; otherwise the database operation failed, contact the administrator |
| `io` | Other `OSError`, `subprocess.SubprocessError` | File or system operation failed; contact the administrator |
| `internal` | Any other exception | Internal plugin error; a retry will not help, contact the administrator |

The bot replies in Chinese. The table explains those replies in English. `public_error_response()` returns message segments you can send directly, while `public_error_message()` returns only the text. Both write an ERROR-level `public_error` log entry with the `plugins.<plugin>` logger and include the traceback. The fields are `component`, `category`, and `error=exc`. Model errors also include `reason_code`, which is `AIRequestError.category`.

The log and reply use the same request ID. The log's `error` is the exception you passed in, expanded by the rules in [Logs and metrics](#logs-and-metrics). The reply uses the exception that decided the reason, so its type and location can be different. Neither the log nor the reply includes the exception message.

Some failures should not disturb the user, such as a failed background task or a silent switch to a fallback. For these, use `log_public_error()`. It writes the same log entry without sending a reply.

Shell, Jupyter, Codex, remote management, and similar operations may contain sensitive information. When you log their status, put the command in `payload`:

```python
log.info(LogEvent("execute", status="started", payload=command))
```

Put command text, code, and paths in `payload`. The log keeps only their lengths and fingerprints. You can still read `status`, `job_id`, and return codes. Log exceptions as `error=exc` at the ERROR level to keep their type, location, and status-like attributes.

## Documentation and test contracts

Finally, write a README for `greet_demo`. Explain what people can do with it, how to turn it on, and where its data is stored. For what belongs in the README and other documents, see [Verification and documentation](#verification-and-documentation). Use this order in every plugin README:

1. Function summary
2. Requirements
3. Command entry points
4. Configuration and credentials
5. Data and permissions
6. Operation and troubleshooting
7. Development verification

Every command and subcommand in the manifest needs both `examples` and `invalid_examples`. At a minimum, plugin tests must cover:

- Whether the manifest can be parsed and the command list is correct
- Normal, edge-case, and invalid input
- Private chats, groups, and different permissions
- Sessions from start to finish
- What happens when an external service is unavailable
- Startup, reload, and shutdown
- Data migration and recovery

## Next steps

- Look up public functions and types in the [API reference](05-api-reference.md).
- Learn about background tasks, built-in web services, and more in [Advanced topics](07-advanced.md).
- Find every plugin in the [plugin manual](09-plugins.md).
