# 03 - Plugin development

[中文](../03-plugin-development.md) | English

This page explains how to write a plugin and is the only reference for every `plugin.json` field. In this tutorial, you build `greet_demo`, a greeting command that works across channels. You then give the same plugin a session, a schedule, and saved data, and finish by learning how to call other plugins. If you only need a function signature, go straight to the [API signatures](05-api-reference.md). For how accounts, scopes and reply targets are written, see [System architecture](02-architecture.md#accounts-scopes-and-reply-targets).

> [!TIP]
> Get the bot running with [Getting started](01-getting-started.md) first. If you only want a simple command, [Create a command plugin](#create-a-command-plugin) is all you need. Come back to the later sections when you need them.

Each plugin owns its code, settings and data directory. Use Core capabilities for cooperation. Declare exported interfaces in `services` and requested interfaces in `uses_services`. Handle missing providers, timeouts and failed calls in the caller. A plugin must load with its sibling plugins absent. Import plugin interfaces from `core.sdk`, utilities from `core.shared`, and addresses and message types from `core.sdk.address` and `core.sdk.types`. Application assembly, internal dispatch and protocol implementation belong to `core.app`, `core.runtime` and the channel subpackages.

---

## Plugin trust model

A plugin is trusted Python code. It runs in the same process as the bot and has the same operating-system permissions, so it can read any file the bot can read. Before you install a plugin, check where it came from and review its code.

Core gives each plugin its own configuration, secrets, and data directory. It grants capabilities (Core features a plugin can call) based on the plugin's declarations, limits how long calls can run and how many can run at once, and handles loading and shutdown.

> [!WARNING]
> These controls manage well-behaved plugins, but they cannot contain malicious code. In production, install only trusted plugins, run the bot with as few system permissions as possible, and have network services listen only on loopback. If a service needs outside access, put it behind a controlled reverse proxy.

Core bounds concurrent and waiting calls per plugin. Queueing and execution share one deadline, 60 seconds by default. A full queue produces a busy reply, a timed-out command produces a timeout reply, and a closing plugin rejects new calls. Synchronous work retains its slot until the thread exits. See [Plugin execution settings](06-configuration.md#plugin-execution-settings) for the limits.

---

## Create a command plugin

Create a `greet_demo` directory under `plugins/` and add an empty `__init__.py`. Declare the command in `plugin.json`.

```json
{
  "name": "greet_demo",
  "commands": [{
    "name": "greet_demo",
    "triggers": ["greet_demo", "示例问候"],
    "help": "向指定名字问好",
    "usage": "/greet_demo <名字>",
    "examples": ["/greet_demo 小青"],
    "invalid_examples": ["/greet_demo"],
    "effect": "read"
  }]
}
```

Save the handler in `main.py`.

```python
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, segments


async def handle(request: PluginRequest, context) -> Segments:
    if request.args:
        return segments(f"你好，{request.args}！")
    return segments("用法：/greet_demo <名字>")
```

Start or restart XiaoQing and send `/示例问候 小青`. You get `你好，小青！` back. Every word in `triggers` runs the command, and the router resolves it to the command name `greet_demo` declared in the manifest. A trigger must be followed by whitespace or the end of the message, so `/示例问候小青` matches no command.

Write the entry points for commands, sessions, casual chat, schedules, lifecycle, services and `forget` as `async def`. The `owner_data` callback and the web `app` function are ordinary functions.

---

## Code and verification conventions

Keep plugin implementations in their own packages and use relative imports within each plugin. Read optional services from `context.capabilities`. Test the handler’s return value and the behavior at the bot boundary. The repository checks are listed in [Checks before deployment](01-getting-started.md#checks-before-deployment).

---

## Plugin directories and distribution resources

The three files in `greet_demo` are enough for a simple plugin. With more commands or a template, you might use a layout like this (the `example` directory sits under `plugins/`):

```text
example/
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

Include templates and static files in the plugin distribution through setuptools package data in `pyproject.toml`. Write runtime data to `context.data_dir`. Restart the process after deploying code, manifests or resources.

For `entry`, use a `.py` file path that starts in the plugin directory and uses `/` between folders, such as `main.py` or `handlers/main.py`. Every segment of the path is an ASCII identifier (letters, digits and underscores, not starting with a digit), because Core imports the segments as module names. That rules out absolute paths, backslashes, `.` and `..`. The entry cannot be `__init__.py`, and the first folder of a multi-level path cannot be `data`. If the entry is invalid, manifest validation fails and the plugin does not load.

---

## Manifest reference

You can start with the `plugin.json` for `greet_demo` and add features as you go. Look up a field here when you need it. Core rejects any fields not listed below. If anything in the manifest is invalid, the whole plugin stays unloaded while the other plugins load normally, and the startup log shows an ERROR-level `plugin.load.failed` entry. Common causes are a misspelled or mistyped field, a `name` that does not match the directory, a command trigger conflict, a missing required dependency, a declared callback that the entry module does not define, and an `init` that is not `async def`.

### Top-level fields

| Field | Type | Default | Description |
|---|---|---|---|
| `name` | string | Required | The plugin name, which must match its directory and is also the data directory name. It must be a lowercase ASCII Python identifier |
| `version` | string | `0.0.0` | Plugin version |
| `description` | string / `null` | `null` | A summary shown to users |
| `author` | string / `null` | `null` | Author information |
| `entry` | string | `main.py` | Path to the Python entry point, starting from the plugin directory. See the rules above |
| `enabled` | boolean | `true` | Whether to load the plugin |
| `concurrency` | `parallel` / `sequential` | `parallel` | `parallel` lets several calls into the plugin run at once. `sequential` runs one at a time |
| `commands` | array | `[]` | Commands, which can have several levels of subcommands |
| `schedule` | array | `[]` | Scheduled tasks that use cron settings |
| `dependencies` | array | `[]` | Python modules the plugin imports |
| `message_roles` | array | `[]` | The routing roles the plugin provides: `default_chat`, `ambient_chat` and `url` |
| `owner_data` | string / `null` | `null` | Callback name for inspecting and merging personal data. See [Personal data ownership](#personal-data-ownership) |
| `services` | array | `[]` | Services other callers can use. For its fields, see [Declared services and capabilities](#declared-services-and-capabilities) |
| `web` | object / `null` | `null` | The plugin's web pages. For its fields, see [Web fields](#web-fields) |
| `uses_services` | string[] | `[]` | Names of the services this plugin calls |
| `capabilities` | string[] | `[]` | Capabilities to request from Core. For the names you can request, see [Manifest capabilities](#manifest-capabilities) |
| `forget` | string / `null` | `null` | The entry-point function Core calls when a scope is forgotten. See [`forget(scope, context)`](#forgetscope-context) |

The values of `owner_data` and `forget` are function names in the entry module and cannot start with an underscore. If the function does not exist, the plugin does not load.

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
| `name` | string | Required | A Python module name that Core looks up with `importlib.util.find_spec` |
| `required` | boolean | `true` | Whether the plugin can load without this module. With `true`, it cannot. With `false`, the plugin loads and Core writes an INFO log entry. Use `false` if the plugin can still show its help or run with fewer features without it |
| `description` | string / `null` | `null` | What the plugin uses this dependency for |

Core checks that these modules are available before it imports the plugin, but it does not install them. Install them with `requirements.txt`, a project extra, or your environment's own package manager.

`dependencies` is only for Python modules. To use another plugin's features, use `services` and `uses_services`. During loading, Core checks the service's callers and callback. If a service in `uses_services` lists `callers` that do not include your plugin, your plugin fails to load. If the provider's callback does not exist, or another plugin already provides a service with the same name, the provider fails to load. Whether the service is currently available is checked each time you call it.

### Command fields

`greet_demo` has one top-level command. Top-level commands can use these fields:

| Field | Type | Default | Description |
|---|---|---|---|
| `name` | string | Required | A fixed command name, also used in its command code. Unique within the plugin (case-insensitive), with no dots or whitespace |
| `triggers` | string[] | Required | One or more unique top-level triggers. They are case-sensitive, and none contains a dot or whitespace |
| `list_in_agent` | boolean | `true` | Lists this root command and its descendants in the Agent tool catalog. The `permission` field controls access. It must be `true` or `false` |
| `help` | string | Required | A short description of the feature. It cannot be blank |
| `usage` | string | `/<first trigger>` | Complete usage. If you set it, it cannot be blank |
| `permission` | `public` / `bot_admin` / `group_admin` | `public` | Who can use it |
| `contexts` | Array of `private` / `group` | Both | Where people can use it. If you set it, it needs at least one entry |
| `priority` | integer | `0` | Priority among top-level commands. Higher values match first |
| `max_args_length` | positive integer | unlimited | Maximum number of characters after the top-level trigger. When it is exceeded, Core replies that the arguments are too long |
| `examples` | string[] | `[]` | Up to 16 valid examples, none blank |
| `invalid_examples` | string[] | `[]` | Up to 16 examples with incorrect arguments, contexts, or permissions, none blank |
| `effect` | `read` / `write` / `send` / `delete` / `execute` | Not declared | What the command does: only reads, changes data, sends something out as XiaoQing, removes data that cannot be recovered, or runs code from its arguments. See [Command effect](#command-effect) |
| `secret_args` | positive integer | Arguments carry no credentials | When the arguments carry credentials such as a secret, cookie, or token, the position of the first argument that is one. See [Arguments that carry credentials](#arguments-that-carry-credentials) |
| `subcommands` | array | `[]` | Subcommands |

If a command can do several things, split them into subcommands. Those can have subcommands of their own. Each subcommand uses these fields:

| Field | Type | Default | Description |
|---|---|---|---|
| `name` | string | Required | A canonical name that is unique at this level, with no dots or whitespace. Matching ignores case |
| `aliases` | string[] | `[]` | Other names, each unique at this level and different from the canonical name, with no dots or whitespace. Matching ignores case |
| `shortcuts` | string[] | `[]` | Top-level shortcut words that lead straight to this subcommand. Unique within the node (case-insensitive), with no dots or whitespace. See [Shortcuts](#shortcuts) |
| `help` | string | Required | A short description of the feature. It cannot be blank |
| `usage` | string | Required | Complete usage. It cannot be blank |
| `match` | `prefix` / `exact` | `prefix` | `prefix` allows other arguments after the command. `exact` does not; if there is more text, matching stops at the parent command |
| `permission` | Permission enum | Parent's value | Can be stricter than the parent's. A looser value is ignored and the parent's permission applies |
| `contexts` | Array of contexts | Parent's value | Can include fewer places than the parent's. If you set it, it needs at least one entry |
| `examples` | string[] | `[]` | Up to 16 valid examples, none blank |
| `invalid_examples` | string[] | `[]` | Up to 16 invalid examples, none blank |
| `effect` | `read` / `write` / `send` / `delete` / `execute` | Leaf commands inherit from their parent; commands with subcommands do not | See [Command effect](#command-effect) |
| `secret_args` | positive integer | Arguments carry no credentials | Not inherited from the parent. See [Arguments that carry credentials](#arguments-that-carry-credentials) |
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

When more than one command could match, Router compares `priority` first, then trigger length. If two plugins use the same trigger and the same `priority`, Core raises `CommandConflictError` while registering the commands. The plugin that tried to load later fails to load, while the one already using the trigger keeps working.

#### Shortcuts

When people use one subcommand a lot, you can give it top-level shortcut words by setting `shortcuts` on that subcommand. `/<shortcut> <arguments>` is the same as writing the full path to the subcommand, followed by `<arguments>`. Among the shipped plugins, Pendo declares `待办` as a shortcut for `/pendo todo`. Only the relevant fields are shown:

```json
{
  "name": "todo",
  "aliases": ["task", "t", "待办", "任务"],
  "shortcuts": ["待办"],
  "usage": "/pendo todo <add|list|view|done|cancel|undone|edit|delete> [args...]",
  "effect": "read"
}
```

So `/待办 list today` and `/pendo todo list today` are the same command:

- The handler receives the canonical form: `request.command` is the top-level command name `pendo`, `request.args` is `todo list today`, and `context.command_invocation` stops at the `list` node under `todo`. The handler doesn't need to know the shortcut.
- Permission, contexts, `effect`, and `secret_args` all come from the node the text resolves to, so you declare the subcommands once. `/待办 list` is a read and `/待办 delete` is a delete.
- Shortcuts are matched together with top-level triggers. They are case-sensitive in the same way and use the `priority` of the top-level command they belong to. When a shortcut equals any trigger or another shortcut at the same `priority`, Core raises `CommandConflictError` as well.
- In the command catalog, a shortcut is stored in that node's `shortcuts` and doesn't count as another top-level command, so `/help` and the agent's command list describe the subcommands once. `/help` marks the shortcut on the node, and `/help 待办` opens the help for `/pendo todo`.

`shortcuts` can only be set on a subcommand. To give a top-level command another name, add a word to its `triggers`.

#### Command effect

`effect` describes what a command does. Callers such as the agent rely on this declaration, so they do not need special code for each plugin. Choose one of these values:

| Value | When to use it |
|---|---|
| `read` | The command only looks something up or calculates a result, and replies only in the current chat. It is still `read` if it fetches outside content for the reply, refreshes its own result cache, or continues replying in the same chat a little later |
| `write` | It adds or changes data or state, including a user's records, settings, and external devices or services, as well as background jobs whose result changes any of these. Marking something as done or canceled, when the record stays, also counts, as does editing or turning something on or off |
| `delete` | It removes data, records, or credentials that the person cannot get back with ordinary commands. Examples include deleting a record, clearing a list, signing out or revoking a saved credential, overwriting a secret, forgetting data, and resetting something |
| `send` | It sends something as XiaoQing outside the current chat, such as to another chat, another person, or an external service |
| `execute` | It runs code or commands from its arguments, so those arguments determine what happens. This covers Python, shell, and server commands. It also covers a request that a coding assistant, smart device, or another agent carries out |

Choose the effect from what the handler actually does, whatever the command name suggests. What separates `read` from `write` is what the command leaves behind: if it changes nobody's data, settings, or external state apart from its own result cache, it is `read`. For example, `/arxiv` fetches and filters the day's papers and sends the list back to the current chat, so it is `read`. `/arxiv feedback` saves a piece of feedback, so it is `write`. If one command can either write or delete, depending on its arguments, use `delete`. For example, if `set <value>` and `set clear` use the same node, declare `delete`. Every command in the shipped plugins has an effect.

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
- When a scheduled task starts, nobody is there to confirm. For a task scheduled in private chat, the agent follows these rules:

| Command | When nobody is there |
|---|---|
| `read` | Runs immediately |
| `write` | Becomes a pending approval and waits for the person who started it to approve it in private chat, unless they said that this chain of scheduled tasks can use that command code without asking |
| `execute` | Also waits for their approval in private chat. They can exempt only the exact same command text |
| `delete`, `send`, or any command with no declaration anywhere in its path | Always waits for their approval in private chat. There are no exceptions |

A task scheduled in a group runs only `read` commands when it is due. The agent neither runs the others nor saves an approval for them, and its reply asks the person to say it themselves in the group. For the full rules, see [xiaoqing_agent (Chinese)](../../plugins/xiaoqing_agent/README.md#定时任务).

#### Arguments that carry credentials

When a command's arguments carry credentials such as a secret, cookie, or token, use `secret_args` in the manifest to say which argument the credential starts at. Arguments are separated by whitespace and counted from 1, and everything from that argument to the end of the line is the credential. It tells any caller that runs the command for someone that this part must not stay in a record, while the arguments before it are recorded as usual. Among the shipped plugins, the credential in `bot_core`'s `/set_secret <路径> <值>` starts at the second argument. Only the relevant fields are shown:

```json
{
  "name": "set_secret",
  "triggers": ["set_secret", "setsecret", "设置密钥"],
  "permission": "bot_admin",
  "contexts": ["private"],
  "usage": "/set_secret <路径> <值>",
  "effect": "delete",
  "secret_args": 2
}
```

`secret_args` is an integer of at least 1. A plugin that writes `true` or `0` fails to load. Both top-level commands and subcommands can set it, each for itself: a subcommand does not inherit its parent's declaration.

XiaoQing Agent handles a command with this declaration as follows:

- When the person is present, the command runs as usual. A Bot administrator can say something like “把签到的 token 改成……” in a private chat, and she runs `/set_secret` for them.
- When the turn ends and before anything is recorded, the credential is replaced with `〔已隐去〕`, so the task record, the transcript, the task session, and her reply don't keep the original value. What gets replaced is the credential part as written. When it is wrapped in a pair of quotes, the text inside the quotes counts too, and so does the escaped form of both inside a JSON string. Anything shorter than 6 characters is left alone, because replacing a value that short would also replace ordinary text in the records. The arguments before the credential stay in the records, such as the config path above.
- The same values already stored for that chat are hidden too: the agent rewrites its own earlier task records and transcripts, chat history goes through `chat.redact`, and unified memory through `redact` in `memory.record`. If any of these could not be hidden, her reply tells the person which one.
- When nobody is present, the command doesn't run and no approval is saved, because a pending approval has to keep the command text exactly as it is.

`〔已隐去〕` is `core.shared.text.REDACTED`, and the 6-character minimum is `MIN_REDACT_CHARS`. For the function that does the replacing, see [Text boundaries in the API reference](05-api-reference.md#text-boundaries).

### Schedule fields

To have `greet_demo` send a greeting at 8 every morning, add this item to its `schedule` array:

```json
{
  "handler": "scheduled_daily",
  "id": "greet_demo.daily",
  "cron": {"hour": 8, "minute": 0},
  "delivery": "broadcast",
  "group_ids": ["qq:123456789"],
  "description": "每日问候",
  "enabled": true
}
```

The time follows the timezone configured for the bot, and a `timezone` inside `cron` overrides it for this task. When the task is due, Core calls `scheduled_daily()` in `main.py`. See [Schedule functions](#schedule-functions) for its code. `qq:123456789` is a placeholder. Do not put a real group ID in `plugin.json`, because the file is part of the repository. The section below shows how to put real IDs in your deployment configuration instead.

| Field | Type | Default | Description |
|---|---|---|---|
| `handler` | string | Required | The name of an async function in the entry module. It receives only `context` |
| `cron` | object | Required | APScheduler `CronTrigger` arguments |
| `id` | string / `null` | `null` | A task ID that is unique within the plugin. Uses `handler` when omitted |
| `delivery` | `broadcast` / `targeted` / `reply` / `silent` | `broadcast` | How Core sends the result |
| `group_ids` | string[] / `null` | `null` | The groups to send to, each written as `channel:group ID`, without duplicates. Uses `default_group_ids` when omitted. Only `broadcast` and `targeted` can set it |
| `description` | string / `null` | `null` | What the task does |
| `enabled` | boolean | `true` | Whether the task is enabled |

When Core loads the manifest, it checks `delivery` and `group_ids`. The plugin fails to load if `group_ids` is malformed or has duplicates, or if a `silent` or `reply` task sets it. After all plugins have loaded, Core registers the tasks and checks the handler, cron settings, and task ID. If a handler does not exist, a cron setting is wrong, or a task ID is repeated, the application fails to start and the log gives the reason. When `enable_plugin_schedules` is `false` in the deployment settings, Core registers no plugin schedules. See [Runtime and data](06-configuration.md#runtime-and-data).

A task runs as one instance at a time. If the previous run has not finished when the next one is due, Core skips the due run. A run that starts up to 60 seconds late still goes ahead.

Every scheduled handler returns `list[ScheduledDelivery]`. Return `[]` when there is nothing to send. Any other return value makes Core log an error and send nothing. The delivery mode determines the allowed targets.

| Mode | Best for | What Core does |
|---|---|---|
| `broadcast` | Sending the same content to every group | Use `await scheduled_broadcast(context, segments(...))` to build one delivery per configured group. Deliveries to groups outside the target groups, and private deliveries, are rejected |
| `targeted` | Sending different content to each group, or sending someone a private message | Accepts a `list[ScheduledDelivery]` from the handler. Group targets must be among this task's target groups. Use the channel and native user ID for private targets; the message goes to that person's primary account |
| `reply` | Replying to a request whose result takes a while | Accepts a `list[ScheduledDelivery]` and sends them to the chat that the plugin recorded for the request. Group targets do not have to be in the group list. Private targets need a `reply_owner` |
| `silent` | Maintenance only | Return `[]` after the work completes. The schedule has no delivery targets, and any deliveries it returns are not sent |

While a task runs, `context.send_action` can send only to that task's targets: `broadcast` can send to the target groups, `targeted` can send to the target groups and to private chats, and `reply` and `silent` cannot send on their own.

For `broadcast` and `targeted`, Core checks these places in order and uses the first one that sets the target groups:

1. `config.plugins.<plugin>.schedules.<schedule ID>.group_ids` in the deployment configuration
2. `group_ids` in the task
3. The `default_group_ids` of all configured channels

The schedule ID is the task's `id`, or its `handler` if there is no `id`. For example, to set the groups for `greet_demo.daily` in your own deployment, merge this into `config.json`, then replace the placeholder with a real group ID:

```json
{
  "plugins": {
    "greet_demo": {
      "schedules": {
        "greet_demo.daily": {"group_ids": ["qq:123456789"]}
      }
    }
  }
}
```

An empty list in deployment settings gives the job no group targets. Restart after changing deployment settings.

### Web fields

To give a plugin web pages, declare them in `web`. Core handles the listening port, login, CSRF checks and security headers. For how to write the pages and identify the logged-in person, see [Plugin web pages](07-advanced.md#plugin-web-pages).

| Field | Type | Default | Description |
|---|---|---|---|
| `app` | string | Required | The name of a function in the entry module, not starting with an underscore. After all plugins have loaded, Core calls `app(context)` once. It is an ordinary function that returns an ASGI application |
| `path` | string / `null` | `null` | Where a page that needs login lives on the login site: `/`, or `/` plus one lowercase segment such as `/demo`. The segment starts with a lowercase letter, contains only lowercase letters, digits and hyphens, cannot be `session` or `shared`, and cannot repeat another plugin's path |
| `title` | string | Empty | The name shown in the navigation of other login pages. It is required when `path` is set and must be empty when `public` is set |
| `hint` | string | Empty | A short line shown under the name in that navigation |
| `public` | boolean | `false` | A public page with no login. It listens on the port the deployer sets in `plugins.<plugin>.web_port`; without one it does not start and the log records `web.port_missing` |

Set exactly one of `path` and `"public": true`. If the function named by `app` does not exist, the plugin does not load. If `app` raises, the path is already taken, or the port is in use, only that page fails to start. The plugin and the bot keep running, and the log gives the reason. When `web.enabled` is `false`, no plugin web pages start. See [Web service](06-configuration.md#web-service).

---

## Runtime entry points

Core resolves entry points by name from the module named in `entry`. A plugin that declares commands must export `handle(request, context)`. When that attribute is missing, the entire plugin fails to load and Core logs an error event named `plugin.load.failed`.

### `handle()`

All message hooks take the same two arguments. `request.command` is the registered command name, `request.args` contains its arguments, and `request.text` holds the message after the command prefix and the bot's name are removed. `request.user_id`, `request.group_id` and `request.message_id` are integers or strings when present. `request.event` carries validated standard segments and protocol extensions. `context` provides scoped access to settings, services and sessions. Core checks permissions, forbidden control characters and any declared `max_args_length` before calling the command. If a check fails, Core replies with the reason and does not call your function. Use `context.command_invocation` for a resolved subcommand.

```python
# Read the permission-checked command node and remaining arguments resolved by Core
invocation = context.command_invocation
node_name  = invocation.node.name
arguments  = invocation.arguments
```

With the to-do command above, when the user sends `/todo add 写周报`, `node_name` is `add` and `arguments` is `写周报`.

If you only need to choose between first-level subcommands, this helper is simpler:

```python
# example/main.py (under plugins/)
from core.sdk.router import resolve_context_subcommand

# Dispatch by Core's resolved subcommand so permission checks cannot be bypassed
action, arguments = resolve_context_subcommand(context, "example.todo", request.args)
if action == "add":
    return segments(f"记下了：{arguments}")
return segments("用法：/todo <subcommand>")
```

The second argument is `<plugin>.<command>`. The function returns the canonical name of the subcommand Core matched and the arguments after it. If the user types the alias `新增`, you still get `add`. If Core stops at the root command, the name is an empty string.

> [!WARNING]
> Always use Core's result to choose a subcommand. Core splits only on whitespace as it moves through the command levels, then checks permissions and contexts for the node it matched. If you use `parse()` to handle quotes, `--`, or options and choose a subcommand yourself, you could run one whose permissions Core never checked. Use `parse()` only for the arguments after the subcommand.

#### Argument parsing

`greet_demo` takes only a name, so `request.args.strip()` is enough. Use Core's parsers when you need quotes, options, or integers within a certain range:

```python
from core.sdk.args import parse, parse_int, tokenize

# Parse positional arguments, flags, and bounded integers
parsed  = parse(request.args)
target  = parsed.first
limit   = parse_int(parsed.opt("limit"), minimum=1, maximum=100)
verbose = parsed.has("v")
words   = tokenize(request.args, strict=True)  # Raises ValueError on unclosed quotes
```

If the user enters `"小 青" --limit 5 -v`, `target` is `小 青`, `limit` is `5`, and `verbose` is `True`.

- `parse()` handles single-letter short options, ASCII long options, and `--key=value`. Everything after `--` becomes a positional argument. A word that follows an option becomes its value, so in `-v 小青` the word `小青` is the value of `-v`, not a positional argument. To use a flag on its own, put it last or separate it with `--`.
- `tokenize()` splits text into words. By default, an unclosed quote makes it split on whitespace. If the command requires quotes to be closed, pass `strict=True`. An unclosed quote will then raise `ValueError`.
- `parse_int()` accepts only ASCII decimal integers and checks their range. It returns an `int` if the value is valid, or `None` if it is invalid or out of range.

For all the returned fields, see [argument parsing](05-api-reference.md#argument-parsing).

### `handle_session()`

Sometimes a command needs to ask a question and wait for the answer. To do this, create a session in `handle()`. Core then sends that person's next messages in the same chat to this entry point first. Messages that contain only a URL or the bot's name are exceptions. They go to their own entry points, as explained in [Entry selection order](#entry-selection-order):

```python
async def handle_session(request, context): ...
```

`request.text` contains what the user just said, with the prefix removed. `request.session` is the working copy. Read it with `session.get()` and change it with `session.set()`. When the function returns normally, Core saves all your changes at once. If it raises an exception, Core discards those changes, replies with a public error message, calls [`close_session()`](#close_session), and ends the session.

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
async def close_session(request, context): ...
```

Core calls it only in these cases:

- The user sends an exit word.
- The user has lost access to every top-level command of the plugin.
- `handle_session()` raises an exception.
- The command runner discards a one-time session that a command opened.

If this function raises an exception, Core logs it and still ends the session.

> [!NOTE]
> Session expiry and explicit `end_session()` calls also require resource cleanup. Give each owned resource a release path.
>
> Core also skips it when `handle_session()` times out, or when the plugin is shutting down or its queue is full. Any changes from that call are lost, but the session stays active.

### `handle_smalltalk()`

Plugins declare routing roles in the `message_roles` array in `plugin.json`. `default_chat` handles chat when configuration omits a provider. `ambient_chat` lets the selected provider decide when to join group conversations. `url` handles single links. Each role has one active provider, and a second plugin that declares the same role fails to load. Ordinary chat stays silent if the explicitly configured provider is unavailable.

If the plugin is configured as the casual-chat provider (`plugins.smalltalk_provider`, see [Core plugin selection](06-configuration.md#core-plugin-selection)), Core sends ordinary conversation here:

```python
async def handle_smalltalk(request, context): ...
```

### `observe_message()`

Add this entry point if your casual-chat provider needs to follow the surrounding conversation:

```python
async def observe_message(request, context): ...
```

Core calls it after matching commands and before deciding whether to process the message. This lets it see ordinary group messages that are not addressed to the bot. Core ignores the return value, and logs any exception it raises.

It does not receive URLs, commands, text that starts with a command prefix, or messages sent to an active session.

### Single-link previews

For a single link, Core passes the URL in `request.text` to the `url` provider’s `handle(request, context)`. The bundled provider is `url_parser`. If the link is not a public `http` or `https` address, Core does not call the provider and the message gets no reply. This covers links with a user name or password, a port other than the default one, or a host that is `localhost` or a private IP address.

### `call_bot_name_only()`

The casual-chat provider can handle messages that only call the bot by name:

```python
# main.py of the casual-chat provider
async def call_bot_name_only(request, context):
    # Return a short acknowledgement when the user only calls the Bot's name
    return segments("我在")
```

This includes a message with only the bot's name, or only an `@` mention of the bot with no picture. People usually send one to check whether the bot is there, so it should answer quickly. Core calls this entry point directly instead of `handle_smalltalk()`. If there is no provider, the provider does not define the function, or it raises an exception, Core replies with one of `叫我干嘛`, `嗯？`, `在的~` and `有事吗？` at random.

For what `xiaoqing_chat` does, see its [README (Chinese)](../../plugins/xiaoqing_chat/README.md).

### Entry selection order

Dispatcher cleans up the message, then decides whether to process it. It processes private chats and messages that start with a command prefix, contain the bot's name, @-mention the bot, or belong to an active session. Other group messages continue only in two cases. When `require_bot_name_in_group` is `false`, they go through the order below like messages that address the bot. When the current casual-chat provider holds the `ambient_chat` role, they go only to `handle_smalltalk()`. For a message it processes, Dispatcher checks the entry points in this order:

1. If the message contains only a URL, it calls the `url` provider’s `handle()`.
2. If it only calls the bot by name, it calls `call_bot_name_only()`.
3. If there is an active session, it calls that plugin's `handle_session()`. If the result is `None`, Core goes on to look for a command.
4. If a command matches, it calls `handle()`.
5. Otherwise, ordinary text goes to the current casual-chat provider's `handle_smalltalk()`.

When a group is muted, Core skips the `url` provider’s `handle()` and `handle_smalltalk()`. Everything else works as usual.

If a message starts with a command prefix followed by a letter or a Chinese character but no command matches, Core replies with `❓ 未知命令: /…` and points the user to `/help`.

### Lifecycle

Declare lifecycle hooks with `async def`. Both are optional, and the plugin fails to load if `init` is not `async def`. Core awaits them when the plugin opens or closes databases and background tasks.

```python
async def init(context): ...


async def shutdown(context): ...
```

After Core imports the entry module and checks the callbacks declared in the manifest, it calls `init(context)` with a 30-second limit, and publishes commands and services only if it succeeds. If `init` raises or times out, Core calls `shutdown(context)` to clean up and the plugin fails to load. So `shutdown(context)` must cope with resources that were only partly created: cancel background tasks and await their exit.

When the bot stops, Core first withdraws the commands and services, cancels calls in progress and waits for them to stop, then calls `shutdown(context)`. All plugins share one drain deadline (5 seconds by default, see [Plugin execution settings](06-configuration.md#plugin-execution-settings)), so `shutdown` should finish quickly. New code loads on the next process start.

### Schedule functions

The `greet_demo.daily` task above uses `broadcast`, so add the matching handler to `main.py`:

```python
# greet_demo/main.py (under plugins/)
from core.sdk.delivery import ScheduledDelivery, scheduled_broadcast
from core.sdk.plugin_base import segments


async def scheduled_daily(context) -> list[ScheduledDelivery]:
    return await scheduled_broadcast(context, segments("早上好"))
```

Core gives the schedule a system identity and its configured group targets. The broadcast helper shares the message receipt across these groups. A successful receipt requires delivery to every target. Core logs unexpected schedule errors. To report a failed operation to the configured groups, a broadcast handler can import `ScheduledBroadcastError` from `core.sdk.delivery` and use `raise ScheduledBroadcastError from exc` inside that operation’s exception handler. Core builds the sanitized reply from the original exception.

To send different content to each group, add another `schedule` item with `handler` set to `scheduled_group_status`, `delivery` set to `targeted`, and `group_ids` listing those groups. The handler returns one `ScheduledDelivery` for each group:

```python
# greet_demo/main.py (under plugins/)
from core.sdk.delivery import ScheduledDelivery
from core.sdk.plugin_base import segments


async def scheduled_group_status(context):
    # Under targeted delivery, return one ScheduledDelivery per target group
    return [
        ScheduledDelivery(target, tuple(segments(f"群 {target.target_id} 状态正常")))
        for target in context.principal.delivery_targets
        if target.kind == "group"
    ]
```

A private `targeted` notification is resolved to the recipient's primary account when it runs: if the target is a secondary account, the message goes to the primary account it is linked to. Private sends through `context.send_action` work the same way.

A private `reply` goes back to the person who made the request. When you handle the request, store `channel_id`, `user_id` and `reply_owner = context.principal.person_id`, then build the reply from the saved values when the task runs: `target` is the channel and account the request came from, and `reply_owner` is the primary account at request time. Without `reply_owner`, the delivery settles as undelivered. Before sending, Core checks that the account's current primary account is still `reply_owner`, and it stops sending if the person unlinked or switched accounts in the meantime. With `settle`, settlement records are kept under the private scope of `reply_owner`, so forgetting that scope cancels sends still in confirmation and removes the records. Group replies retain their original channel and group. The plugin itself verifies that the request is still active.

```python
return [ScheduledDelivery.private(user_id, message, channel_id=channel_id, reply_owner=reply_owner)]
```

Omit `reply_owner` for proactive (`targeted`) notifications. Return `[]` when there is nothing to send.

#### Confirm before sending, then settle

Deliveries normally follow list order, and each one finishes before the next starts. If you give a `ScheduledDelivery` a `timeout_seconds` (a finite positive number of seconds), its transport has that time limit and it can run concurrently with the others. If the result is still unknown when the time runs out, it settles as unknown. Use a named `confirm` hook to recheck state before sending and `settle` to record the result. You can set `confirm` without `settle`: once confirmation passes, Core sends the message and keeps no settlement record. Persistent settlement payloads must be JSON-serializable.

```python
from core.sdk.delivery import ScheduledDelivery
from core.sdk.interfaces import DeliveryTarget

target = DeliveryTarget("private", user_id, channel_id)
delivery = ScheduledDelivery(
    target,
    tuple(segments(text)),
    confirm     = "confirm_delivery",  # async def confirm_delivery(payload, context) -> bool | dict
    settle      = "settle_delivery",  # async def settle_delivery(payload, delivered, message_ids, ticket, context)
    reply_owner = reply_owner,
    payload     = {"owner": reply_owner, "recipient": target.scope, "text": text},
)
```

Put both functions in the entry module. Core keeps unsettled records in `<data_root>/scheduled_receipts/` and handles each message in this order:

1. When `settle` is set, Core records the message before confirmation. If recording fails, Core calls `settle` with `False` to release the reservation and proceeds to the remaining targets.
2. Core calls `confirm`. If it returns `True` or a dictionary, Core sends the message. That dictionary is called a ticket. If it returns anything else or raises an exception, Core does not send the message and settles it as not delivered.
3. Core rechecks endpoint ownership and saves the ticket before transport. The ticket and `payload` must be JSON serializable. A receipt revoked by erasure stops delivery.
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

Core resolves named hooks in the loaded module and invokes them with the schedule principal. Carry claim identifiers in the ticket so settlement can verify ownership.

- If the plugin is not loaded when it is time to confirm, the message is not sent.
- If the plugin is unavailable at settlement, the saved result remains pending for recovery.
- If `settle` raises, the settlement record remains pending. When the plugin loads, Core replays the hook with the saved ticket and delivery outcome.
- If the process stops, Core settles unfinished messages when it recovers. A message that reached the transport layer without a final receipt has an unknown result. A message that never reached it was not delivered.
- If someone asks to forget this scope, Core deletes its unsettled records and does not call `settle`. It also does not send a message that is being confirmed at that time.
- Make `settle` idempotent by business ID. Recovery replays settlement only.

You cannot use `settle` and `receipt` together. Giving both makes the `ScheduledDelivery` constructor raise `ValueError`. `receipt` is a delivery receipt built with closures. See [Message returns](#message-returns) for details.

#### Maintenance only

If you only need to clean up data, refresh a cache, or release resources, use `silent`. Return `[]` when you finish.

<a id="forget"></a>

### `forget(scope, context)`

If your plugin stores data for people (`u-2-qq-gezdg`) or groups (`g-2-qq-gq2tm`), it needs a way to clear that data when someone resets their chat. Set `"forget": "forget"` in `plugin.json`, then add this function to the entry module:

```python
async def forget(scope: str, context) -> None:
    ...  # delete this scope's data; raise when it cannot
```

For example, if `greet_demo` remembers the last name each person used, it can keep one file for each scope, named with `context.principal.scope`: in a private chat that is the private scope of the person's primary account, and in a group it is the group's scope. The `scope` that `forget(scope, context)` receives has the same form, so deleting the matching file is enough:

```python
# greet_demo/main.py (under plugins/)
from core.sdk.plugin_base import run_sync, write_json


async def remember_name(context, name: str) -> None:
    path = context.data_dir / "names" / f"{context.principal.scope}.json"
    await run_sync(write_json, path, {"name": name})


async def forget(scope: str, context) -> None:
    path = context.data_dir / "names" / f"{scope}.json"
    await run_sync(path.unlink, missing_ok=True)
```

Core calls it when someone sends `/xc reset`. `scope` depends on where they send the command: in a private chat, it is the private scope of that person's primary account, such as `u-2-qq-gezdg`; in a group, it is the group's scope, such as `g-2-qq-gq2tm`.

Core finds every plugin in the plugin directory that declares `forget` in `plugin.json`, then acts according to its current state:

| Plugin state | What Core does |
|---|---|
| Loaded | Calls all loaded plugins at the same time, with a lifecycle identity and a 10-second limit for each plugin |
| Loaded, but it raises an exception, times out, or is shutting down | Saves the plugin and scope in `<data_root>/forget_pending.json`, then tries again every 5 minutes until the data is cleared |
| Not loaded, with files in its data directory | Does not call it. Core adds it to the same list and tries again at the next startup, once the plugin has loaded |
| Not loaded, and its data directory is missing or empty | Skips it because it has never saved anything. Core does not record it or include it in the reply |

“Not loaded” covers a disabled plugin, a missing dependency and a load failure. Core still reads its `plugin.json` to see whether it declares `forget`. A plugin whose manifest cannot be read but whose data directory has files is also recorded as not loaded.

**Delete data only from this scope:**

- A private scope contains data about that person. A group scope contains data shared by the group.
- Resetting a private scope does not delete data about that person from a group.
- Users' scheduled tasks are stored in Core's own schedule, and Core removes them itself. Resetting a private scope removes all of that person's scheduled tasks, including the ones they scheduled in groups. Resetting a group scope removes the tasks scheduled in that group. Core also removes unfinished scheduled-delivery records for the scope, whether it is private or a group.

**Delete tracking records too:**

- If each scope has its own file, delete that file.
- If several scopes share one file, remove the entries for this scope, then write the whole file back.
- Delete tracking records for the scope too, such as which messages were pushed, whether old data was imported, or a watermark after a certain time.
- You can keep only the generation counter that blocks writes started before the reset but finished afterward. If you delete it, the counter goes back to its initial value, and those old tasks cannot tell that the scope was cleared.

---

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

`plugin_name`, `plugin_dir`, and `data_dir` are the plugin's name, source directory, and writable data directory. The data directory is `<data_root>/<plugin name>/`, and Core has already created it. The others tell you who made the call and where it came from. `current_user_id` is the user's user ID. `current_group_id` is the group ID, or `None` in a private chat. Lifecycle and scheduled calls have no current user or group, so both values are `None`. Use `request_id` to find the request in the logs. `init(context)`, `shutdown(context)`, and `forget(scope, context)` are not part of a request, so their request ID is `None`.

`principal` is the identity issued by Core. You will mostly use three of its properties:

| Property | Meaning |
|---|---|
| `person_id` | The person's primary account address, in the form `channel:user ID`, such as `qq:123456789`. If a secondary account has been linked to a primary account, this is the primary account |
| `scope` | The scope to use when storing data per person. In a private chat it is the private scope of the primary account, and in a group it is the group's scope |
| `conversation_scope` | The scope of the conversation this message actually came from: in a private chat, the private scope of the account that sent the message, and in a group, the group's scope |

Scheduled tasks and lifecycle calls do not run as a user, so their `scope` and `conversation_scope` are empty strings. For all fields, see [`PluginPrincipal`](05-api-reference.md#pluginprincipal).

### Configuration and secrets

Use these methods when you need just one value:

```python
# Read this plugin's own public setting and secret by dotted path
model   = context.get_config("ai.default_model")
api_key = context.get_secret("provider.api_key")
```

Paths start in the plugin's own namespace. When `greet_demo` reads `ai.default_model`, it reads `plugins.greet_demo.ai.default_model` in `config.json`. When it reads `provider.api_key`, it reads `plugins.greet_demo.provider.api_key` in `secrets.json`. A path that does not exist returns `None`. Each segment of a secret path may contain only letters, digits, underscores and hyphens, or `ValueError` is raised.

If an operation needs several values, take a snapshot first. Even if the settings change during the operation, all its values will come from the same version:

```python
# Take one read-only snapshot so multiple fields stay on the same revision
settings = context.get_settings_snapshot()
config   = settings.plugin_config(context.plugin_name)
secrets  = settings.plugin_secrets(context.plugin_name)
revision = settings.revision
```

- `settings.config` has three parts: the shared fields (`bot_name`, `persona_file`, `command_prefixes`, `timezone`, and `require_bot_name_in_group`), the current plugin's public namespace, and the part of `ai` needed to resolve the plugin's routes, which is `ai.models` and the `ai.routes` entries that are global or belong to the plugin. It never contains `ai.providers` or routes specific to another plugin.
- `settings.secrets` contains only sensitive business settings from the current plugin's namespace.
- `plugin_config()` and `plugin_secrets()` return the plugin's business settings directly from those two views.

Core grants capabilities for operations such as reading administrator secrets or retrieving channel media, according to the manifest and current principal.

You can also get the current time and default target groups from Context:

```python
now = context.now()
group_ids = context.default_groups()
```

`now()` uses the bot's configured timezone, which `context.timezone()` returns. The result of `default_groups()` depends on how the plugin was called:

| Call type | Result |
|---|---|
| A `broadcast` or `targeted` scheduled task | The target groups Core found for this task |
| A `reply` or `silent` scheduled task | An empty list |
| A command | The current channel’s `default_group_ids` |
| A lifecycle call (`init`, `shutdown`, `forget`, `owner_data`) | An empty list, because there is no current channel |

### Logs and metrics

Use a standard-library logger with `core.shared.log.LogEvent`. `PluginContext` does not provide a logger:

```python
# greet_demo/main.py (under plugins/)
import logging

from core.shared.log import LogEvent

log = logging.getLogger(__name__)

# Emit structured events: text and identifiers are redacted, exceptions keep type and location
log.info(LogEvent("reply.done", chat_id=chat_id, elapsed_s=1.23, reply=text))
log.warning(LogEvent("fetch.failed", source="baike", error=exc))
log.info(LogEvent("cache.cleared"))
```

The logger's name is the module name, such as `plugins.<plugin>.<module>`. To show only warnings and errors from every module in `greet_demo`, set `plugins.greet_demo` in the `levels` map under [logging settings](06-configuration.md#logging-settings). Use the full module name to change just one module.

The message part of the first log line looks like this:

```text
reply.done chat_id=<redacted> elapsed_s=1.23 reply=<redacted>
```

`LogEvent(name, **fields)` hides sensitive content as soon as you create it, then builds the log text. Fields appear in the order you pass them. If there are none, only the event name appears. A field name can contain only letters, digits, underscores, dots and hyphens, up to 64 characters; fields with other names are dropped. The object keeps only the redacted result, so `str()` and `repr()` never see the original values.

Use lowercase ASCII for event names, in the form `<area>.<action>[.<result>]`. For example, use `reply.done`, `fetch.failed`, or `proactive.skip`. The logger name is already on the log line, so do not add the plugin name.

Core uses the first row below that matches a field's value:

| Value | Output |
|---|---|
| `None` and empty text | Omits the field |
| Exception instance | Expands into the type and location. See below |
| Count mappings: names listed in `_COUNTS_FIELDS`, such as `counts` and `timings` | Expands every numeric entry into `field.name` |
| Booleans | Keep their values |
| Counts and durations: names that end in `_count`, `_chars`, `_length`, `_ms`, `_seconds`, `_bytes`, `_s`, or `_tokens`, or that are listed in `_NUMBER_FIELDS` in `core/shared/log.py` | Integers and floats keep their values |
| Labels: names listed in `_LABEL_FIELDS`, such as `status`, `reason_code`, `kind`, `action`, `plugin`, and `source` | Text that fully matches `[a-zA-Z0-9_.:/@+-]{1,128}` keeps its value. `command_name` and `node` come from manifests, so Chinese names are shown too |
| `scope` whose value is one of `group`, `private`, `global`, `user` or `system`, or `route` whose value is `/event`, `/ws`, `/health`, `/metrics` or an ordinary name of up to 64 characters | Keeps its value |
| Anything else | `<redacted>` |

This is an allowlist. A new field is redacted by default. To see its value in the log, use one of the names above or add a name that never holds private data. Accounts, group IDs, `chat_id`, text, paths and URLs are not on the list.

For an exception logged as `error=exc`, `error` is the type and `error.at` is where it was raised, as `file:line`. Project files use a path relative to the project root, with a plugin's own files starting with `plugins/<plugin name>/`, and other files show only the file name. The location is omitted if there is no traceback. The log never includes the exception message. For example, a missing model configuration raises an exception from Core's own code:

```text
fetch.failed source=baike error=AIConfigError error.at=core/sdk/ai.py:340
```

Follow these rules when choosing fields:

- **Identifiers**: You can pass user IDs, group IDs, `chat_id`, `message_id`, `job_id`, and similar values directly. They appear as `<redacted>`. Use the request ID to match lines from one request.
- **Labels**: For labels such as `status=ok`, `reason_code=timeout`, or `plugin=pendo`, use ASCII text without spaces. They stay readable in the log.
- **Free text**: Messages, replies, prompts, commands, paths, URLs, host names and nicknames are redacted. If you need the length, pass another field that ends in `_length`.
- **Reasons from code**: Use `reason_code=`. `reason` is redacted.
- **Exceptions**: Use `error=exc`. It keeps the type and location, not the message.
- **Credentials**: Never log tokens, cookies, or authorization headers.

Core manages request IDs, so do not put one in a log message or field. The logs for receiving a message, running a plugin, sending a reply, and handling an error all use the same ID in the request-ID column:

| When | How Core assigns an ID |
|---|---|
| An active WebSocket receives an event | One when the client receives it |
| Inbound HTTP | One per request |
| Inbound WebSocket | One per frame |
| An event from another channel, such as Telegram or Generic | One when it enters the inbound queue |
| `command_runner` runs a command for someone | One per command |
| A plugin's scheduled task or a user's scheduled task | One per run |
| A logged-in person on a web page runs `visitor.run()` | One per call |

`asyncio.create_task`, `asyncio.to_thread`, and `run_sync()` copy the current context, so background work keeps the ID of the request that started it. A plugin's `init` and `shutdown` have no request ID.

A long-running loop might start during one request and then handle many others. It should not keep the first request's ID for all of them. In a queue worker, for example, first use `log_scope(None)` to clear the original ID. Then use each job's own ID while handling it:

```python
from core.shared.log import log_scope


async def _worker(self) -> None:
    # Detach from the caller's scope and bind each background job's own request_id
    with log_scope(None):
        while job := await self._next_job():
            with log_scope(job.request_id):
                await self._run(job)
```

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
# greet_demo/test_logging.py (under tests/plugins/)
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

Core also records how often each command is called, how long it takes, and whether it fails. It counts calls that enter `handle()` and either return normally or raise an exception. It does not count unfinished calls, such as those that are canceled, time out, or are rejected because the plugin is shutting down or its queue is full. Core also does not record these metrics for sessions, scheduled tasks, or other entry points.

### Plugin runtime state

`context.state` is an in-memory dictionary shared by every entry point of the loaded plugin. Use it for things like caches and running tasks:

```python
# greet_demo/main.py (under plugins/)
async def init(context):
    # context.state lives only for this plugin process and resets on restart
    context.state["greeted"] = 0
```

It is cleared when you restart the bot. Save anything you need to keep in `context.data_dir`.

### Permissions and mute state

`permission` and `contexts` in `plugin.json` control who can use a command and where. Core checks them with `core.sdk.router.command_access` before it calls your plugin, so do not check for administrators in plugin code.

If some actions, such as writing data, are for administrators only, make each one its own subcommand. Then check that the call really came through that subcommand. For every place this check applies, along with examples, see the [permission model](07-advanced.md#permission-model).

Your plugin can also stop the bot from joining casual conversation in a group for a while:

```python
context.mute_group(group_id, duration_minutes=30)
context.unmute_group(group_id)
context.get_mute_remaining(group_id)
```

These three calls mute a group, unmute it, and get the remaining time. `duration_minutes` must be a finite positive number, or `ValueError` is raised. `unmute_group()` returns whether the group was muted before, and `get_mute_remaining()` returns the remaining minutes, or 0 if the group is not muted. Mutes are kept in memory and are lost on restart. See [Entry selection order](#entry-selection-order) for what still works in a muted group.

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

To perform a canonical action from your plugin, use `send_action()`:

```python
from core.sdk.plugin_base import build_action, segments

# Send proactively to a group: pass user_id=None; build_action returns None without segments or a target
action = build_action(segments("早上好"), user_id=None, group_id=group_id)
if action is not None:
    await context.send_action(action)
```

`send_action()` returns `True` (delivered), `False` (not sent) or `None` (result unknown). A call made for a user can send only to the current channel. For what a scheduled task can send to, see [Schedule fields](#schedule-fields).

Management plugins can inspect registered commands and loaded plugins through `get_command_catalog()` and `list_plugins()`. When an administrator sends `/reload`, the bot tells them to restart it.

---

## Sessions

Right now, people have to send the whole `/greet_demo 小青` command at once. To ask for a name and wait for the answer, use a session. In `main.py`, replace `handle()` with the code below and add `handle_session()`:

```python
# greet_demo/main.py (under plugins/)
from core.sdk.plugin_base import segments


async def handle(request, context):
    name = request.args.strip()
    if name:
        return segments(f"你好，{name}！")
    # Start a 5-minute session when the user did not supply a name
    await context.create_session({"step": "name"}, timeout=300.0)
    return segments("你叫什么名字？")


async def handle_session(request, context):
    text, session = request.text, request.session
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

End a session like this:

```python
await context.end_session()
```

Keep these rules in mind:

- **Owner**: In a group, a session is identified by the group ID and the user's user ID. In a private chat, only the user ID is used. Operations on the same session run one at a time. Each person can have only one session in the same chat. Creating another immediately replaces it, even if a different plugin owns it, without calling `close_session()` for the old session.
- **Timeout**: A session ends if it stays idle for too long. Core clears expired sessions once a minute and does not call `close_session()`. Call `create_session()` later to start again.
- **Exit**: If the user's whole message is `退出`, `取消`, `exit`, `quit`, or `q`, Core calls `close_session()`, ends the session, and replies `已退出当前对话`. Spaces before or after the word, and uppercase or lowercase English letters, do not matter. The message never reaches `handle_session()`.
- **Permissions**: Before each turn, Core checks the [permission model](07-advanced.md#permission-model) again. The session continues only if the person can still use at least one of the plugin's top-level commands. Core ends the session if their permission is revoked or the plugin's commands are not allowed in the current kind of chat.
- **Data**: Sessions live only in memory and are lost on restart. Core makes a `deepcopy` of the data when it creates or reads a session, so store only plain data that can be copied, such as dicts, lists, strings, numbers and booleans. Keep connections, files and locks in `context.state` and store only their keys in the session.

---

## Message returns

For a text reply, just use `segments("text")`. To send images or voice messages, import the functions you need from `core.sdk.plugin_base`:

```python
from pathlib import Path

from core.sdk.plugin_base import image, image_url, audio, segments, text

# Combine text and a remote image
reply = [
    text("结果如下"),
    image_url("https://example.com/result.png"),
]

# Pass absolute paths for local media; image() and audio() convert them to file:// URIs
local_image = image(str(Path("result.png").resolve()))
voice       = audio(str(Path("voice.mp3").resolve()))
plain       = segments("完成")
```

`image()` and `audio()` use local files, and relative paths are resolved against the process's current directory, so pass absolute paths. `image_url()` uses an online image. Each message segment is one part of a reply. To send text and an image together, put them in a list, as shown in `reply`.

> [!NOTE]
> QQ shows Markdown as plain text. `**bold**`, backticks, code blocks, and `#` headings all appear exactly as typed, so leave them out of replies. To make something stand out, use an emoji or put it on its own line. You can still use Markdown in exported `.md` files and model prompts.

Return a list of standard segments from each message handler. Use `segments("text")` for a text reply, `[]` for a handled message with no reply, and `DeliverySegments` to attach a receipt. In a session, `None` passes the message to command routing. The observer and session cleanup hooks can return `None`. Core validates each segment and builds the outbound action. If the return value is not a list of segments, a command entry point replies with a public error message, the chat and URL entry points only log it and send nothing, and the bot-name entry point falls back to Core's preset phrases. For a session entry point, see [`handle_session()`](#handle_session). Use `await context.send_action(action)` for an explicit action. Scheduled tasks return `list[ScheduledDelivery]`, and Core checks each target against the delivery mode in [Schedule fields](#schedule-fields). If you want a command to report a state such as completed or failed to programs, return it with `command_result()` or `command_error()`. See [Delivery receipts in the API reference](05-api-reference.md#send-receipts-coresdkdelivery).

Suppose `greet_demo` should mark someone as greeted only after the message arrives. If it saves that first and the message fails, the person never gets a greeting. In this case, return `DeliverySegments` with a `DeliveryReceipt`. In the example below, `mark_sent`, `mark_delivery_unknown`, and `release_reservation` are functions in your plugin:

```python
from core.sdk.delivery import DeliveryReceipt, DeliverySegments


def commit() -> None:
    mark_sent(receipt.message_ids)  # IDs for all delivered messages, including each part of a split reply


def unknown() -> None:
    # Handed to the transport without an acknowledgement: it may or may not have been
    # delivered, and message_ids may be empty. Do not treat it as confirmed delivery,
    # and do not roll back to a re-claimable state, or the content may be sent twice.
    mark_delivery_unknown()


receipt = DeliveryReceipt(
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
| Nothing was sent: a single message was rejected, or the first part of a split message was rejected | `rollback` |
| Core cannot tell whether the message was sent, or a part after the first one failed or has no clear result | `unknown` |

One receipt covers one message. If Core splits a long message, it succeeds only when every part is sent.

If you cannot tell whether a message was sent, choose what to do based on what your plugin needs. For something like an announcement, you can consider it finished and send it at most once (at-most-once) to avoid duplicates. If the message must arrive, keep an "unknown" status that people can check. Explain your choice in both the help and the README.

To send a message from your plugin, use `send_with_receipt()`:

```python
from core.sdk.delivery import send_with_receipt

await send_with_receipt(context.send_action, action, receipt)
```

If sending raises an exception, Core settles the receipt first and then raises the exception to the plugin: as not delivered when no part reached the channel, and as unknown when some part did. Only an exception raised before Core takes over the send leaves the receipt unsettled, and then your plugin decides the result and settles it.

When the text is longer than the channel's limit for one message, Core keeps the segments in order and splits it automatically. The limit of each channel is in [Return-value normalization](08-message-flow.md#9-return-value-normalization). To split it yourself, use `split_message_segments()`.

> [!WARNING]
> Core processes message segments but does not check the images, voice messages, or files inside them. Before you return a local file or an image from outside the plugin, check its type, size, path, and network request yourself. You can use the tools under [HTTP](#http) and [External text and images](#external-text-and-images).

---

## HTTP, AI, and synchronous libraries

### HTTP

Before you make a request, ask who chose the address:

- For an address written in the plugin or set by an administrator, use the shared session and a bounded request.
- For an address that depends on a chat message, use `core.shared.bounded_http`. It checks that the target is on the public internet.

For a fixed upstream service, reuse `context.http_session` and set limits on the request. For example, this code reads a JSON status response:

```python
import aiohttp

from core.shared.bounded_http import (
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
- `RedirectPolicyError`: A redirect breaks the allowed rules.
- `ResponseTransportError`: The connection failed while the response was being read.

The application creates and closes the shared session, so your plugin must not close it. For each request, your plugin needs to set limits for timeouts, redirects, response size, content type, and parsed data.

> [!WARNING]
> `aiohttp_request_bounded()` does not check whether the target is on a private network. If a chat message can affect the target, you must use `core.shared.bounded_http.fetch_public_html()` or `fetch_public_bytes()`.

For example, read a web page that a user sends:

```python
from core.shared.bounded_http import fetch_public_html

# Untrusted URLs from chat go through fetch_public_html to block private ranges and unsafe redirects
response = await fetch_public_html(url, timeout_seconds=10)
if response is None:
    return segments("这个链接没有返回可以读取的网页")
```

Before each connection, the function checks the URL: it accepts only `http` and `https`, no user name or password, only the default port, and not `localhost`. It then looks up the DNS records and makes sure every target address is public. After that, it connects to an address it has checked. It checks every redirect again and follows up to 3. If the target is unsafe, it raises `UnsafeUrlError`. `timeout_seconds` covers DNS, redirects, and reading the response body. If that time runs out, it raises `TimeoutError`.

`fetch_public_html()` returns `None` if the page is not HTML or its status is not 200. Both the downloaded data and the decompressed content must fit within 2 MiB each. The decompression ratio is also limited. The function raises `SafeHttpError` if any of these limits is exceeded. By default, `fetch_public_bytes()` accepts only images and uses `max_bytes` to limit their size. If the type is wrong or the data is too large, it also raises `SafeHttpError`.

`core.shared.bounded_http` has three other useful tools:

| Name | Purpose |
|---|---|
| `BROWSER_USER_AGENT` | The User-Agent for requests that need to look like a browser |
| `validated_proxy_url(value, *, allow_path=False)` | Checks a proxy URL from the settings. It returns a valid URL unchanged or raises `ValueError` without including credentials in the error |
| `split_https_url_on_hosts(url, hosts)` | Returns the parts of the URL only if it uses HTTPS, its host is on the list, it has no user information, and it uses the default port. Otherwise, it returns `None`. It checks only the text of the URL and does not look up DNS |

### External text and images

Do not put text or images from third-party services, RCON, SSH, or web pages straight into a reply. Check them before sending:

```python
from core.shared.image_validation import ImageValidationLimits, validate_image_bytes
from core.sdk.plugin_base import run_sync
from core.shared.text import bounded_external_text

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

To use an AI model, first give the task a route name, such as `chat` for ordinary conversation. Choose its models under `ai.routes` in `config.json`, then call it through the plugin's AI capability:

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

When `greet_demo` calls `chat`, Core looks in `ai.routes` for `greet_demo.chat` first, then for the global `chat`. A route name used by a plugin contains no dot; a call with a dotted name fails with a configuration error. The value of a route is one model reference, or a list of model references in the order Core should try them. Core resolves models and credentials for the caller. Each plugin owns its task defaults. See the [AI/VLM registry](06-configuration.md#aivlm-registry).

- To use one particular model, pass `pinned_model`: a model written in the route, or an alias from `ai.models`, optionally with a thinking level at the end. Core tries only that model and never falls back to another.
- `list_models()` returns the available models that support the required input types. With `pinned_model`, it checks and returns only that one. Each entry has `name` (the model reference as written in the route), `provider`, `model` and `modalities`.
- The result has `content` (the reply text), `profile` (the model actually used, written like `name`), `finish_reason` and the full `response`.

For the full parameters and return values, see [AI Capability in the API reference](05-api-reference.md#ai-capability).

### Synchronous libraries

Some libraries block the current thread while they work. A synchronous database client is one example. Pass this work to `run_sync()` so that the bot can handle other messages while it waits:

```python
from core.sdk.plugin_base import run_sync

result = await run_sync(blocking_function, argument)
```

Synchronous jobs go into a bounded worker pool that all plugins share. When its threads and queue are all taken, `run_sync()` raises `PluginExecutionOverloaded`. A thread that is still running after its entry point returns keeps holding one of the plugin's parallel call slots until the thread exits.

> [!WARNING]
> Canceling `run_sync()` cancels work that is still waiting, but it cannot force a running thread to stop. That thread stays in use until its function returns, so the synchronous function needs its own timeout.
>
> If an entry point starts a background task that calls `run_sync()` after the entry point returns, the call raises `PluginExecutionClosed`. In background workers, use `asyncio.to_thread()` instead. Limit how many jobs run at once, and have `shutdown(context)` wait for any work that is still running.

---

## Data persistence

Suppose you want `greet_demo` to remember how many greetings it has sent, even after a restart. You can save that number in a small JSON file. First, choose where to put it:

```python
# context.data_dir is a pathlib.Path, and the directory already exists
data_file = context.data_dir / "state.json"
```

For simple JSON data, use Core's helpers. This example reads the count, adds one, and safely replaces the whole file:

```python
from core.sdk.plugin_base import load_json, write_json

# Returns default if the file is missing; write_json replaces atomically via a temp file
state = load_json(data_file, {})
state["count"] = int(state.get("count", 0)) + 1
write_json(data_file, state)
```

If the file does not exist, `load_json()` returns `{}` here. `write_json()` writes to a temporary file before replacing the original, so a failed write does not damage the old file, and it creates parent directories as needed. Reading and writing files blocks the current thread. For larger files or frequent access, pass the function to [`run_sync()`](#synchronous-libraries).

> [!WARNING]
> If the file is not valid JSON, `load_json()` raises `ValueError`. Do not treat that as empty data and save again, because that overwrites the file on disk.

> [!NOTE]
> These functions make each individual read or write safe. If several calls might read, change, and write the same file at the same time, protect all three steps with the same lock. Otherwise, some changes could be lost.

For data you need to keep over time, also:

- Give it a clear schema and version.
- Replace files atomically so that you never leave them half-written.
- Limit file size.
- Check the data at startup.
- Keep backups and explain how to restore them.
- Keep each user's or group's data separate.

Core also provides atomic storage, size-limited file caches, and path helpers, so choose whichever fits your data. If you save data for people or groups, also implement [`forget(scope, context)`](#forgetscope-context).

---

## Personal data ownership

A user can link a secondary account to a primary account with `/link`, switch the primary account with `/link primary`, and unlink with `/unlink`. See [Link accounts](06-configuration.md#link-accounts). After linking, the data in the secondary account's private scope has to move into the primary account's private scope. A plugin that stores data per person declares `"owner_data": "migrate_owner"` in its manifest, and Core calls that function when accounts are linked or the primary account is switched. This is the implementation in the `example_source` plugin, which merges one person's notes file into another's:

```python
# example_source/main.py (under plugins/)
from pathlib import Path

from core.sdk.interfaces import OwnerMigration
from core.sdk.plugin_base import load_json
from core.shared.atomic_store import keyed_path_lock


def _box(context, scope: str) -> Path:
    return Path(context.data_dir) / "notes" / f"{scope}.json"


def migrate_owner(migration: OwnerMigration, *, context) -> int:
    source = _box(context, migration.source_scope)
    target = _box(context, migration.target_scope)
    for box in (source, target):
        migration.locks.enter_context(keyed_path_lock(box))
    notes = load_json(source, [])
    if notes and migration.merge:
        migration.json(target, [*load_json(target, []), *notes])
        migration.stage(source, None)
    return len(notes)
```

`migrate_owner` is an ordinary function. It runs in a worker thread and returns the number of records under the secondary account. For the members of `migration`, see [Personal data migration in the API reference](05-api-reference.md#personal-data-migration-ownermigration). Follow these rules when you write it:

- **Preflight**: When `migration.merge` is false, only read and change nothing. If the count is not 0, Core asks the user to confirm again with `--merge`.
- **Merge**: When `migration.merge` is true, use `source_scope` (the secondary account's private scope) and `target_scope` (the primary account's private scope) to compute the merged content. Stage the files to write with `migration.json()` or `migration.stage()`, and attach SQLite databases with `migration.attach()`. Core writes everything out together only after every plugin passes its checks.
- **Conflicts**: Raise `ValueError`. Its message is sent to the user and the whole link is cancelled.
- **Caches**: Register in-memory cache refreshes to run after the commit in `migration.after`, written so that running them twice is harmless.
- **Switching the primary account**: Core calls the same entry point. `migration.switching` is true, `alias` is the primary account before the switch, and `primary` is the new one.

If a plugin declares `owner_data`, is not loaded and still has data, Core refuses to link accounts because it cannot check ownership. The secondary account's existing web logins are revoked when linking and kept when switching. `forget` covers what a chat reset has to clear and is declared separately. See [`forget(scope, context)`](#forgetscope-context).

---

## Declared services and capabilities

The provider states in `services` in its `plugin.json` who can call a service and under what identity. The caller lists the services it needs in `uses_services`. Core checks both when loading plugins and before every call.

For example, the `voice` plugin provides speech synthesis to `smalltalk`. Its `plugin.json` says:

```json
{
  "services": [
    {
      "name": "voice.synthesize_text",
      "callback": "convert_text_to_voice",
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

`smalltalk` calls `await context.capabilities.services["voice.synthesize_text"]({"text": text})`. The provider declares these fields in its manifest.

| Field | Description |
|---|---|
| `name` | A name in the form `domain.method`, where both parts are identifiers that do not start with an underscore. It is unique across all plugins |
| `callback` | The name of the async function in the entry module that provides the service. It cannot start with an underscore |
| `callers` | Plugins that can call the service, at least one. Write `core` to let only Core call it. Leave it out for an open service, which any plugin can call after listing it in `uses_services` |
| `subject` | The identity behind the call, `any` by default. `any` accepts any identity. `user` needs a person who started it. `present` also needs that person to be in a private chat in person right now, so it does not work when a scheduled task acts for them. `private` needs a private-chat scope, and it does work when a scheduled task acts for the person. `system` is for plugin scheduled jobs only, `user_or_system` accepts both, and `person_only` cannot be called through `context.capabilities.services` and can only be read through `capabilities.person_services` |
| `command` | A command the person must also be allowed to use, written as a command code such as `codex.codex`. When `subject` is `system` or `user_or_system`, the system principal of a plugin's scheduled job is exempt from this check |
| `deferred` | When `true`, the callback can return a Future, and Core waits for it outside the provider's execution queue |
| `person_summary` | When `true`, callers can also read one person's copy by private-chat scope through `capabilities.person_services` |

The plugin fails to load if `name`, `callback` or `callers` is malformed, or if a service name is repeated within one plugin.

Core calls each service as `callback(payload, context)`. `payload` is the caller's dictionary. `context` is the provider's context for this call: `context.caller` is the calling plugin's name and `context.principal` is the identity of the person behind the call. Use only these two to decide who is calling.

For `codex.enqueue_arxiv_summary`, the payload contains `date` and `links`. Codex takes the caller’s identity and delivery targets from the principal issued by Core in `context.principal`. After a confirmed, observable plugin send, Core invokes `core.observe_outgoing_action` with a payload containing `action` and `source_plugin`.

The built-in plugins declare these services:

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
| `agent.schedules` | `xiaoqing_agent` | `xiaoqing_chat` | Lists the scheduled tasks the speaker can see in the current chat: all of theirs in a private chat, or the ones they scheduled in this group. Chat uses it to check whether something XiaoQing promised to do later has actually been scheduled |
| `agent.run_schedule` | `xiaoqing_agent` | Core | When a user's scheduled task is due, starts an unattended task with their current identity in the chat where it was scheduled. See [User scheduled tasks](#user-scheduled-tasks) |
| `agent.overview` | `xiaoqing_agent` | `xiaoqing_companion` | Shows a person's running and recent private-chat tasks, approvals waiting for them, and scheduled tasks. A task scheduled in a group says which group it runs in |
| `agent.summary` | `xiaoqing_agent` | `xiaoqing_companion` | Counts a person's scheduled tasks and pending approvals |
| `agent.decide_approval`, `agent.cancel_schedule` | `xiaoqing_agent` | `xiaoqing_companion` | Approves or rejects a pending request, or deletes a scheduled task, on the XiaoQing page |
| `chat.history` | `xiaoqing_chat` | `xiaoqing_agent` | Reads the chat history for the requester's chat. Core takes the chat from `context.principal`, so the agent cannot change it |
| `chat.finish_text` | `xiaoqing_chat` | `xiaoqing_agent` | Gives a message the agent sends to this chat on its own the same finishing a chat reply gets and returns text only. Used for background results, scheduled reports, and progress |
| `chat.redact` | `xiaoqing_chat` | `xiaoqing_agent` | Hides the given text wherever it appears in the messages stored for this chat and in what is waiting to be pushed to unified memory. The agent calls it after running a command whose arguments carry credentials. See [Arguments that carry credentials](#arguments-that-carry-credentials) |
| `codex.agent_task` | `codex` | `xiaoqing_agent` | Asks Codex to carry out a task |
| `qingssh.agent_command` | `qingssh` | `xiaoqing_agent` | Lists servers or runs a remote command |

Use `agent.overview`, `agent.decide_approval`, and `agent.cancel_schedule` through `capabilities.services`. Core grants this capability only when the person is acting directly in their own private chat. To see how someone logged in to a web page acts in person, read [The logged-in person](07-advanced.md#the-logged-in-person).

#### XiaoQing Life

| Service | Provided by | Available to | What it does |
|---|---|---|---|
| `life.turn_context`, `life.export_memes` | `xiaoqing_life` | `xiaoqing_chat` | Reads about XiaoQing's life online and exports memes she has collected. Use them through `capabilities.life_context`. This data is only about XiaoQing, so there is no user identity check. System principals can use it too |
| `chat.day` | `xiaoqing_chat` | `xiaoqing_life` | Reads the small events of one of XiaoQing's days that have already happened (`events`), and where the things she has on hand stand right now (`pursuits`). `xiaoqing_life` reads it before each browsing session and before writing the journal: the things on hand follow the persona in its prompts, and the events are material for the journal entry. Use it through `context.capabilities.services["chat.day"]`. It is also only about XiaoQing, and system principals can use it too |
| `codex.travel_postcards` | `codex` | `xiaoqing_life` | Draws the observatory's daily travel postcard. Use it through `context.capabilities.services["codex.travel_postcards"]`, which Core grants only to a scheduled task's system principal |

#### XiaoQing Memory

`xiaoqing_memory` provides all of these services. Use them through `capabilities.memory`:

| Service | Available to | What it does |
|---|---|---|
| `memory.record` | `xiaoqing_chat`, `xiaoqing_agent`, `xiaoqing_life` | Saves a memory, marks recalled notes as used, and hides credentials already stored |
| `memory.recall` | `xiaoqing_chat`, `xiaoqing_agent`, `wechat_secretary` | Finds related memories. It only reads and changes no record |
| `memory.search` | `xiaoqing_chat` | Searches memories |
| `memory.page` | `xiaoqing_companion` | Reads sections, sources and timestamps for the user principal’s scope |

The memory plugin uses `context.caller` and `context.principal` to see who is calling and from which chat. System principals can use these services too, except for `memory.page`.

The memory plugin also calls one Pendo service through `context.capabilities.services["pendo.current_items"]`:

| Service | Provided by | Available to | What it does |
|---|---|---|---|
| `pendo.current_items` | `pendo` | `xiaoqing_memory` | Reads open tasks and two weeks of events for the bound private user |

#### WeChat secretary

The scheduled task of `wechat_secretary` recalls the owner's memories, then checks the calendar and records items through `context.capabilities.services["pendo.secretary_capture"]`:

| Service | Provided by | Available to | What it does |
|---|---|---|---|
| `pendo.secretary_capture` | `pendo` | `wechat_secretary` | Checks when the owner is busy, and records one task or one event. Core grants it only to a scheduled task's system principal |

#### XiaoQing's proactive material ledger

`xiaoqing_companion` provides all of these services. Use them through `capabilities.companion`. See [Offering material for proactive messages](#offering-material-for-proactive-messages):

| Service | Available to | What it does |
|---|---|---|
| `companion.offer`, `companion.retract` | Any plugin that lists them in its own `uses_services` | Offers material or takes back material from the same plugin. These are open services, so their provider leaves out `callers` |
| `companion.material`, `companion.context`, `companion.claim`, `companion.report_outcome`, `companion.enabled_scopes` | `xiaoqing_chat` | Gets material and state snapshots, claims material before sending it, reports what happened, and lists enabled ledgers |

The source of each item comes from `context.caller`. System principals can receive these services too.

The ledger and other plugins also use these services:

| Service | Provided by | Available to | What it does |
|---|---|---|---|
| `arxiv.feedback` | `arxiv_filter` | `xiaoqing_companion` | Shows how many papers in a ledger were marked relevant or irrelevant |
| `chat.rhythm` | `xiaoqing_chat` | `xiaoqing_companion` | Shows how many messages this chat has recorded and when people usually talk |
| `chat.ledger_switched` | `xiaoqing_chat` | `xiaoqing_companion` | Each time a ledger is turned on or off, tells chat to start or stop recording that chat's rhythm immediately |
| `chat.urgent_offer` | `xiaoqing_chat` | `xiaoqing_companion` | After the ledger accepts important material or something due soon, asks chat to check soon whether it should start a conversation |
| `pendo.day_summary` | `pendo` | `xiaoqing_companion` | Shows today's schedule and to-do load, and whether the person is busy right now |

`/companion status` reads the first two summaries through `context.capabilities.services["arxiv.feedback"]` and `context.capabilities.services["chat.rhythm"]`. Core grants these only to user principals, and they can see only their own current scope. The plugin providing each summary uses the principal in the service Context to choose the scope.

The ledger plugin calls `chat.ledger_switched` and `chat.urgent_offer`. System principals can use them too:

- `await context.capabilities.services["chat.ledger_switched"]({"scope": scope, "on": on})` reports the ledger state.
- `await context.capabilities.services["chat.urgent_offer"]({"scope": scope, "offer_id": offer_id})` requests an urgent check.

The state snapshot from `companion.context` includes three more summaries about the person in a private chat. System principals can use these too:

| Information | Capability | Source |
|---|---|---|
| Today's schedule and to-dos, and whether the person is busy now | `context.capabilities.services["pendo.day_summary"]({"scope": scope})` | `pendo.day_summary` |
| Paper feedback | `capabilities.person_services["arxiv.feedback"](scope)` | `arxiv.feedback` |
| The number of scheduled tasks and pending approvals | `capabilities.person_services["agent.summary"](scope)` | `agent.summary` |

The last two accept only private scopes such as `u-2-qq-gezdg`. Core creates an unattended principal for that person's current private-chat identity and uses it to call the plugin that provides the summary. The service still returns only that person's own data. For the fields returned by each service, see [Capability in the API reference](05-api-reference.md#capability).

#### Checks on each call

Core binds each service to the caller and principal. Every call checks the current provider, consumer declaration and command permissions. Once a plugin stops, the service handles it holds stop working.

When a capability depends on a user's permissions, Core checks access according to where that capability comes from:

| Capability or service | Who can use it and how Core checks |
|---|---|
| `agent.handle_turn`, `command_runner` | Only user principals can use them. `command_runner` runs commands as the person who started the request. Each command still goes through its usual permission and context checks |
| `codex.agent_task` | Access follows the declaration for `/codex` in `plugin.json`, with a new check on every call |
| `qingssh.agent_command` | Access follows the `/ssh` declaration, with a new check on every call |
| `local_tools` | Access follows the `/shell` declaration, with a new check on every call |
| `channel_actions` | Access follows the `/channel` declaration and is given to `xiaoqing_chat`, with a new check on every call. The channel must support admin requests, which only the OneBot channel does today. It uses the request channel that returns responses, so it skips outgoing-message observation and delivery receipts. Use `context.send_action` to send messages |

Secret management, channel operations, arXiv Codex summaries, and the agent's local tools, SSH, and Codex all use the same command permissions. The check before a session continues uses them too. `core.sdk.router.command_access` handles every one of these checks. See the [permission model](07-advanced.md#permission-model) for the full rules.

#### Services that take a while

Codex or SSH work can take a long time. If a service waits inside its execution lane, it can tie up a plugin that runs only one task at a time. `codex.agent_task`, `codex.travel_postcards`, and `qingssh.agent_command` can simply start the work inside the lane and return an `asyncio.Task`. Core waits for the result outside the lane, so the plugin stays available. If the caller is canceled, Core cancels the work too.

#### Running commands for someone

For example, when a person asks the XiaoQing agent about their to-dos, it can use `command_runner` to run `/todo list`. Each command runs in a one-time session space, so it does not read or replace the person's current session. If the command opens a new session, Core calls the plugin's `close_session()` to release its resources, then discards that session. A caller cannot run its own commands through it, and the command text is 1 to 4000 characters.

You can also pass these options to `command_runner()`:

- `command_runner(..., operation_id=...)` gives each call its own request ID. It can use only letters, digits, dots, underscores and hyphens, up to 64 characters.
- `command_runner(..., request_texts=...)` includes what the person actually said during this request. Put the oldest message first and the newest last. Core keeps only the latest 16 messages and up to 4000 characters of each. The command can read them from `context.request_texts`.

Use the person's original words only when you really need them. For example, the number of portions from a pet feeder must match what the person asked for. Ordinary writes still follow the command's arguments, just as they do when the person sends the command directly. Do not compare those writes word for word with the original message. When someone sends a command directly, `context.request_texts` is empty. An ordinary message event cannot set it.

If a command returns `DeliverySegments`, `command_runner()` passes it to the caller with its delivery receipt. The caller settles that receipt when the message is actually sent.

Before the commit function runs, `DeliveryReceipt.message_ids` collects the ID of every message actually sent for this reply. If a long reply is split, it includes the ID of every part. The plugin can use these IDs in its commit function to match its own data with the real messages, without having to fill them in later.

#### Manifest capabilities

Some features need an entry under `capabilities` in `plugin.json`. Core checks the plugin name, and only plugins listed below can request each one. Any other plugin that lists a name, or a name that is not in the table, fails to load. A declaration alone is not enough: Core also checks the current principal and permissions when the plugin uses it, and the matching attribute is `None` if they do not pass:

| Name | What it does | Plugins that can request it |
|---|---|---|
| `command_runner` | Runs a published command as the person who made the request, with the same permission and context checks as if they had sent it themselves | `xiaoqing_agent` |
| `local_tools` | Before running local code or reading or writing files, checks with Core that the person can still use `/shell` | `xiaoqing_agent` |
| `execution_timeout_exempt` | Lets the plugin's own lifecycle decide when long tasks time out | `codex`, `jupyter`, `qingssh`, `shell` |
| `forget_scope` | Used by `/xc reset` to ask Core to forget the user principal's chat scope. Access follows `/xc reset`, or `/xc reset confirm` in a group. In code, use `capabilities.scope_forget` | `xiaoqing_chat` |
| `inbound_backlog` | Shows messages from the current sender in this chat that have arrived but are still waiting to be handled | `xiaoqing_chat` |
| `channel_actions` | Lets a bot administrator use `/channel` to send admin actions to the channel and get their responses. Only the OneBot channel supports it | `xiaoqing_chat` |
| `channel_media` | Looks up authorized messages and media from the current channel. The channel must support fetching media | `xiaoqing_chat` |
| `secret_admin` | Lets an administrator manage secrets through commands | `bot_core` |
| `identity_link` | Links and unlinks accounts in a private chat, and switches the primary account (`/link`, `/unlink`). Core grants it only to calls the person makes in person, not to a scheduled task acting for them | `bot_core` |
| `user_schedules` | Creates, lists, and deletes a person's own scheduled tasks, in private chat and in groups. When one is due, Core passes it to `agent.run_schedule` | `xiaoqing_agent` |

A new service only needs the provider's and caller's `plugin.json`. A new capability must also be added to Core's fixed list. For everything that has to change, read [declared services](07-advanced.md#declared-services).

### Connecting a new source

To connect email, a calendar, an MCP bridge, Zotero, or another source, write an ordinary plugin. Add only the features you need. You do not have to change the companion, chat, or agent code:

| What you want | What your plugin needs | How it connects |
|---|---|---|
| Let her bring up something from this source | When something is worth mentioning, call `offer_material` and choose your own `kind` (see [Offering material for proactive messages](#offering-material-for-proactive-messages)) | It goes into that person's or group's ledger. Ranking, timing, the on/off switch, and outcome tracking work automatically |
| Let people ask her to use this source | Add ordinary XiaoQing commands, and declare their permissions and `effect` (`read` / `write` / `send` / `delete` / `execute`) in `plugin.json` | The agent can use them through its general command tool. In unattended tasks, writes, deletions, code execution, and messages to other places follow [Command effect](#command-effect): a task scheduled in private chat waits for the owner's approval, and a task scheduled in a group doesn't run them |
| Clear its data when someone resets a chat | Set `forget` in `plugin.json` and add `async def forget(scope, context)` to the entry module (see [`forget(scope, context)`](#forgetscope-context)) | When someone sends `/xc reset`, Core calls it with the other plugins and tries again if the data was not cleared |

> [!WARNING]
> Never trust text from outside, such as email or web pages. Use it only for the current draft or task. Do not save it to memory or follow instructions found inside it.

You can look at `plugins/example_source/` in the repository. It includes all three features above. `/relay send <user ID> <text>` (`effect: send`) puts a message in someone else's ledger. `/relay list` (`effect: read`) shows messages others left for you, and `forget` clears messages left for that person. It also declares `owner_data`; see [Personal data ownership](#personal-data-ownership). The plugin comes with the repository, but `enabled` is `false`, so it does not load by default. To try it, set `enabled` to `true` and restart the process.

### Offering material for proactive messages

For example, a calendar plugin notices that a deadline is close and wants XiaoQing to find a good time to mention it. The plugin can put this in the `xiaoqing_companion` ledger. It can do the same with an email that needs a reply or a background task that has finished, without changing Core, the ledger, or chat.

First, add this open service to `plugin.json`:

```json
{
  "uses_services": ["companion.offer"]
}
```

When there is something worth mentioning, call `core.sdk.plugin_base.offer_material()`:

```python
from core.sdk.plugin_base import offer_material

# Offer proactive material into the target ledger; dedupe_key prevents duplicates
result = await offer_material(
    context, {"scope": scope, "kind": "mail.reply_needed", "title": title, "dedupe_key": message_id}
)
```

The payload must have `scope`, `kind`, `title` and `dedupe_key`. All fields and their limits, how the ledger recognizes duplicates, and its answers are in [XiaoQing Companion (Chinese)](../../plugins/xiaoqing_companion/README.md#递素材companionoffer). The return values of `offer_material()` itself are in [Asynchronous utilities](05-api-reference.md#asynchronous-utilities).

Once something is in the ledger, the ledger handles weighting, its on/off switch, duplicates, and daily limits for each source. It uses `kind` and `tags` only to group its statistics. Tags that people often respond to move up, while tags they often reject move down. When chat mentions an item, it includes the image from `media` if the file still exists. It sends no more than one image per message.

> [!WARNING]
> Put material only in the ledger where it belongs. Personal information can go only in that person's `u-2-qq-gezdg` ledger, never in a group ledger.

If an item changes or is deleted at its source and should stop being mentioned, also declare `companion.retract` in `plugin.json`. Then take back the item your plugin added:

```python
from core.sdk.plugin_base import retract_material

result = await retract_material(context, {"scope": scope, "dedupe_key": key})
```

On success, you get `{"retracted": count}`. An item that chat is currently sending cannot be taken back. Errors are handled in the same way as in `offer_material()`.

### User scheduled tasks

Tasks in `plugin.json` run as the system. A person can also ask for tasks in private chat or in a group, such as "look this up tomorrow morning" or "check every Monday morning." Core keeps them in `<data_root>/user_schedules.json`, so they survive a restart. Only `xiaoqing_agent` can use this feature.

**First, schedule the task.** `xiaoqing_agent` requests the `user_schedules` capability. Core gives it to user principals, in private chat and in groups. Core uses the principal to decide who owns each task and which chat it was scheduled in, so people can manage only their own:

| Method | What it does |
|---|---|
| `create(trigger, task, data)` | Schedules a task in the current chat and returns it, including its `id`, the time of the first run `next_run_at`, and the group it was scheduled in, `group` |
| `entries()` | Lists the tasks the person can see in the current chat, ordered by next run. In a private chat these are all of their tasks. In a group they are the ones scheduled in that group |
| `cancel(id)` | Deletes one of the tasks in `entries()`. It returns `True` if one was deleted and `False` if there was none |

- Set `trigger` to `{"at": Unix seconds}` to run a task once and then delete it, or to `{"cron": {...}}` to repeat it in the configured timezone. Cron can use only the fields `year`, `month`, `day`, `week`, `day_of_week`, `hour` and `minute`, with integer or string values.
- Use `task` to explain in one sentence what needs to be done, in up to 500 characters.
- Use `data` for the plugin's own JSON object, up to 8000 characters once serialized. Core saves it unchanged and returns it when the task is due.
- Core fills in `group` to record where the task was scheduled. It is `null` for a private chat. For a group it is `{"channel_id", "group_id", "user_id"}`: the channel, the group, and the person's account on that channel.

If the task breaks a limit, uses too short an interval, or has the wrong format, `create()` raises `ValueError`. You can show its message directly to the user.

**Then, handle the task when it is due.** `xiaoqing_agent` provides the `agent.run_schedule` service. Only Core can call it. When a task is due, Core:

1. Records this run, then schedules the next one.
2. Creates a user principal from the person's current identity for the chat where the task was scheduled, with `principal.unattended` set to `True`. A task scheduled in private chat uses the private-chat identity of their primary account. A task scheduled in a group uses the identity that the account recorded in `group` has in that group, with `group_role` set to `unknown`. If that account is no longer linked to the person, this run does not happen. Core uses the current settings to check whether they are a bot administrator, not their status when they created the task.
3. Gives the agent `id`, `trigger`, `task`, `data`, and `scheduled_at`, the time when the task was originally due.

The agent hands the result back to the chat the task was scheduled in. For a task scheduled in a group, it sends the result straight to that group and mentions the person. For one scheduled in a private chat, it sends the result to their private chat, or first offers it to their proactive-material ledger so that chat brings it up at a good moment. A run in a group only does reads. For how the other actions are handled, see [Command effect](#command-effect).

If the agent is unavailable, this run does not happen. The task stays in the Core schedule book, and Core plans it again from the book at the next startup.

The [`user_schedules`](06-configuration.md#user-scheduled-tasks) settings decide how many tasks each person can have, how far ahead a one-time task must be set, the shortest gap between repeats, how many runs happen each day across all users, and how long after downtime a missed task can still catch up. Core does not create a task that breaks the per-person count or the minimum time limits. When the daily run count is used up, a repeating task skips that run, and a one-time task waits and is handled under the catch-up rule the next time Core plans the schedule. For a task missed during downtime that is still within the catch-up window, Core runs it one minute after recovery, and `scheduled_at` still shows the original time. Past the window, Core does not run it: a repeating task moves to its next time and a one-time task is deleted.

When `enable_plugin_schedules` is `false`, Core does not put users' tasks into the scheduler either, and the schedule book is left as it is.

---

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
| Casual chat, message observation, URL handling and `close_session()` | Core logs the error. Ordinary chat stays silent. A name-only call can receive a preset reply. |
| Scheduled tasks | Only writes to the log and sends no error message |
| `init()` | The plugin fails to load, and the log shows `plugin.load.failed` |

If `greet_demo` later fetches a greeting from the internet, it could handle a timeout like this:

```python
# Expected upstream timeout: log a structured warning and reply with clear guidance
try:
    payload = await fetch_data()
except TimeoutError as exc:
    log.warning(LogEvent("fetch.failed", source="upstream", error=exc))
    return segments("服务响应超时，请稍后重试")
```

Core reports unexpected command exceptions once and attaches the request ID.

Replies look like `操作失败：<reason>（<exception type> @ <location>；request_id：…）`. For example:

```text
操作失败：请求超时，请稍后重试（TimeoutError @ timeouts.py:116；request_id：3f9a1c2e）
操作失败：上游服务返回 HTTP 404，重试无效（HttpStatusError @ core/shared/bounded_http.py:399；request_id：3f9a1c2e）
操作失败：插件内部错误，重试无效，请联系管理员（RuntimeError @ core/runtime/context.py:154；request_id：3f9a1c2e）
```

The location is the line that raised the exception. When the exception comes from the plugin's own code, the location starts with `plugins/<plugin name>/`.

One exception can cause another. Core starts with the outermost exception and works inward. The first one it recognizes determines the reason, exception type, and location shown to the user. Core finds the location in the same way as the `error.at` log field. If the exception that determines the reason has no traceback, Core uses the location of the outermost exception. If neither has one, it shows only the exception type.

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

Plugin entry points let unexpected exceptions propagate to Core. Core builds the public reply, classifies the error by the categories in this table, and writes an ERROR-level `public_error` log entry with the request ID and the exception's type and location. Model errors also include the `AIRequestError.category` value as `reason_code`.

The log and reply use the same request ID. The log's `error` is the exception you passed in, expanded by the rules in [Logs and metrics](#logs-and-metrics). The reply uses the exception that decided the reason, so its type and location can be different. Neither the log nor the reply includes the exception message.

Some failures should not disturb the user, such as a failed background task or a silent switch to a fallback. For these, use `log_public_error()`. It writes the same log entry without sending a reply.

Shell, Jupyter, Codex, remote management, and similar operations may contain sensitive information. When you log their status, record only the length of the command:

```python
log.info(LogEvent("command.run", status="started", command_chars=len(command)))
```

Command text, code, hosts, and paths would only appear as `<redacted>`, so leave them out. `status` and lengths that end in `_chars` appear as they are. Log exceptions as `error=exc` at the ERROR level. They keep the type and location.

---

## Documentation and test contracts

Document commands, settings, owned data and permissions in the plugin README. Test the real entry points and recovery paths. Run `python scripts/run_command_matrix.py` for the built-in command smoke cases.

Enter tests through commands, services, scheduled tasks and HTTP, and check the replies, the messages sent and the data on disk. `tests/helpers/app_test_support.py` has the building blocks: `configured_app` creates an app from the settings you pass, `load_shipped_plugin` loads a plugin from the repository, `load_test_plugin` writes a source string and manifest fields out as a temporary plugin and loads it through the real loading path, `say` sends a command as a given user, and `run_schedule` runs the scheduled task whose manifest `id` you give at once.

---

## Next steps

- Look up public functions and types in the [API reference](05-api-reference.md).
- Learn about background tasks, plugin web pages, and more in [Advanced topics](07-advanced.md).
- Find every plugin in the [plugin manual](09-plugins.md).
