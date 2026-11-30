# 📦 09 - Plugin manual

[中文](../09-plugins.md) | English

Find the plugin for what you want XiaoQing to do. Each entry starts with what the plugin can do for you, then gives common commands and their results, followed by settings, permissions, and limits. Your instance may load only some of these plugins. In QQ, send `/plugins` to see which ones are loaded, or `/help <command>` to see the syntax and aliases your version accepts. Examples keep the actual QQ commands, so some contain Chinese words.

> [!TIP]
> Start with [Getting started](01-getting-started.md) if XiaoQing isn't running yet. Before you change a setting, check the [activation matrix](06-configuration.md#activation-matrix) to see whether `/reload` is enough or you need a restart.

## ⌨️ Use the help catalog

If you forget a command, you can look it up step by step in QQ:

```text
/help
/help <插件名>
/help <命令路径>
/help <稳定命令 code>
/help search <关键词>
/help json <插件名>
```

| What you look up | What you see |
|---|---|
| Overview (`/help`) | Each plugin's name, command count, main command, and a short description |
| A plugin (`/help pendo`) | Its top-level commands |
| A command with subcommands (`/help pendo todo`) | Its direct subcommands |
| A command with no further subcommands (`/help pendo todo add`) | Full usage, aliases, valid and invalid examples, who can use it, where it works, and its command code |
| A keyword (`/help search 提醒`) | Matching commands |
| JSON (`/help json pendo`) | A structured catalog for programs |

A command code (`code`) is a fixed identifier, such as `pendo.pendo.todo.add`, that you can look up directly. Add `page N` to the end of a lookup to move between pages. Here are a few to try:

```text
/help pendo
/help pendo todo
/help pendo todo add
/help minecraft
/help shell
```

### How to read the entries

`/plugins` lists only the plugins loaded by the current process. Plugin settings live in these places:

| Setting | Where it goes |
|---|---|
| Public settings | `config.plugins.<plugin_name>` |
| Credentials, such as passwords and tokens | `secrets.plugins.<plugin_name>` |
| AI routes, which list the models to try and their order | `config.plugins.<plugin_name>.ai.routes` |

The `config.` and `secrets.` prefixes point to `config/config.json` and `config/secrets.json`. For example, `secrets.plugins.chat.token` means the `token` field inside `chat`, under `plugins`, in `config/secrets.json`. A path that starts with `plugins.` is in `config/config.json`.

There are three permission levels. Each level can also use commands from the levels above it:

| Permission | Who can use the command |
|---|---|
| Public or everyone | Anyone who can chat with XiaoQing |
| Group administrator | The current group's owner and administrators |
| Bot administrator | QQ IDs listed in `admin_user_ids` in `config/secrets.json` |

## 📌 Core and personal management

### `xiaoai`: Xiaomi Home and XiaoAi bridge

Ask about or control your Xiaomi Home devices with a message in private chat. Only Bot administrators can use this plugin:

```text
/米家 家里温湿度多少
/米家 关灯泡，开台灯
/米家 北京未来三天天气
```

These examples check the home temperature and humidity, turn off a bulb and turn on a desk lamp, and ask for Beijing's three-day forecast.

**First use**

1. Install the dependencies with `python -m pip install -e ".[xiaoai]"` in the Python environment that runs XiaoQing, then send `/reload`.
2. Send `/小爱 登录` in private chat. Use the Xiaomi Home app to scan the QR code XiaoQing sends you.
3. When XiaoQing lists your speakers, send `/小爱 选择 1` to link the first one.
4. To use natural language, also set a model in `plugins.xiaoai.ai.routes.plan`. The `设备` (devices) and `能力` (capabilities) commands, along with structured calls, don't need a model.

**Common commands**

| Command | Result |
|---|---|
| `/米家 <natural language>` | Looks up or controls devices as you ask |
| `/米家 设备` | Lists device names and online status. Devices with the same name also show an ID. |
| `/米家 能力 <ID>` | Lists what you can check, change, and run on a device. You can also use the device name. |
| `/米家 天气城市 北京` | Saves Beijing as your default city, so you don't need to name a city when you ask about the weather |
| `/米家 份量 <ID> 10` | Saves an estimated portion size of 10 grams for a feeder |

The plugin finds the properties, actions, and events each device exposes through MIoT, Xiaomi's device specification. Structured calls give you exact control. The XiaoQing agent also uses these commands to check and control devices for you.

**What it can and can't control**

- Temperature and humidity come directly from your sensors. Weather comes from Open-Meteo.
- You can only turn infrared bulbs on or off. Infrared air conditioners also support mode, temperature, fan, and swing. Selected controls, including exact fan levels and swing, are sent silently through your XiaoAi speaker. The reply marks them as unconfirmed. Infrared devices don't report their status, so check the device itself.
- Every 30 minutes, the plugin checks authorization and renews it automatically. If you need to log in again, XiaoQing privately reminds the linked user.

See the [plugin guide (Chinese)](../../plugins/xiaoai/README.md) for safety checks, feeder rules, and troubleshooting.

### `bot_core`: Core management

Anyone can look up commands and see which plugins are loaded. Bot administrators can also reload settings and plugins, quiet XiaoQing in a group, manage secrets, and check runtime metrics from QQ.

**Main commands**

| Command | Scene and permission | Function |
|---|---|---|
| `/help [query] [page N]` | Public | Browse or search the command catalog. |
| `/help json [query] [page N]` | Public | Return a structured catalog. |
| `/plugins` | Public | Show loaded plugins. |
| `/reload` | Bot administrator | Reload settings and plugins, then report the result and duration. |
| `/闭嘴 [duration]` | Bot administrator, group | Pause ordinary replies in this group. |
| `/说话` | Bot administrator, group | Resume ordinary replies in this group. |
| `/set_secret <path> <value>` | Bot administrator, private | Update an existing secret path. |
| `/get_secret <path>` | Bot administrator, private | Show a masked value or an object's key names. |
| `/metrics` | Bot administrator | Show uptime, success rate, errors, and slow plugins. |

**Reload**: After you send `/reload`, XiaoQing first replies `✅ 配置已重载，插件正在后台重载，完成后通知`. This means the new settings are published and the plugins have started reloading in the background. When they finish, XiaoQing sends another message in the same chat with the result and time taken.

**Quiet XiaoQing**: `/闭嘴` lasts 10 minutes if you don't give a duration. You can also enter `30` for 30 minutes, `1.5h`, `2小时` for two hours, or `30分钟` for 30 minutes. The maximum is 24 hours. Ordinary chat and link previews stop in that group. Commands, active sessions such as a guessing game, and short replies to XiaoQing's name keep working. Send `/说话` to turn ordinary replies back on immediately.

**Manage secrets**

- Use dots between path names, such as `plugins.signin.yingshijufeng.sid`. `/set_secret` can change only an existing path, then publishes a new version of the settings.
- `/get_secret` never shows a full value. Masking depends on its type. Lists and objects show only their size, while strings with at least 12 characters show the first and last 2 characters. If the path points to an object, the reply lists its key names instead.
- You can also edit `secrets.json`, for example to add a path. If you change only this file and it is complete and valid, Core keeps using the old secrets. It privately tells the administrators which field paths changed, without including their values. Check the paths, then send `/reload` to confirm the new secrets.

> [!WARNING]
> Values you send with `/set_secret` stay in your QQ chat history with XiaoQing. Replace the credential if that history might have been exposed.

Core services handle reloads, quiet periods, secrets, and metrics, so this plugin stores no data of its own. See the [Bot Core README (Chinese)](../../plugins/bot_core/README.md) for all aliases, accepted secret values, and reload details.

### `pendo`: Personal time and information management

Keep track of events, tasks, notes, journals, and accounts in chat. Pendo reminds you when something is due, and you can search, import, and export your data. Use the web console when you want to organize everything, or a Scriptable widget for a quick look on your iPhone. Everyone can use Pendo, but its commands work only in private chat. Each QQ user's data is kept separate.

**Quick entries**

```text
/pendo
/pendo help <event|todo|note|diary|ledger|search|settings|web>
/日程 ...
/待办 ...
/日记 ...
```

`/日程`, `/待办`, and `/日记` are shortcuts for `/pendo event`, `/pendo todo`, and `/pendo diary`. Try these:

```text
/pendo event add 明天9点组会，提前30分钟提醒
/pendo todo add 写周报 plan:2030-05-01 cat:工作 p:2
/pendo ledger quick 35.5 午饭 cat:餐饮 account:微信
```

They add a meeting at 9:00 tomorrow with a 30-minute reminder, a task to write a weekly report, and a lunch expense. If the command succeeds, XiaoQing shows what she saved and its ID. For example, a new task starts with `✅ 已添加待办`, followed by its title, planned date, and ID. Use this ID to view, edit, or delete the item.

**Events**

```text
/pendo event add <内容>
/pendo event record <JSON> [--force]
/pendo event list [today|tomorrow|week|month|year|YYYY-MM|start..end]
/pendo event view <id>
/pendo event edit <id> <内容>
/pendo event delete <id>
/pendo event reminders <list|set|delete|confirm> ...
```

Use `event add` to create an event, and write the time as you normally would. If it overlaps another event, Pendo first explains the conflict. If you agree to keep both, run the `event record` command Pendo gives you. You don't need to write an `event record` command yourself for normal use.

A weekly meeting is a recurring event. A conference with separate dates for registration, submissions, and the event itself is a multi-node event. Both kinds have two types of ID:

- A collection ID refers to the whole event. Editing or deleting it affects the whole collection.
- A leaf ID refers to a single occurrence or node.

If you set a total number of occurrences (`COUNT` in the recurrence rule), it applies to the whole series. Your chosen date range doesn't change it.

**Tasks**

```text
/pendo todo add [内容] [plan:YYYY-MM-DD] [deadline:YYYY-MM-DDTHH:MM]
/pendo todo list [today|open|done|cancelled|overdue|upcoming|inbox]
/pendo todo view <id>
/pendo todo done|cancel|undone <id>
/pendo todo edit <id> <字段>
/pendo todo delete <id|cat:分类>
```

`plan:` is the day you want to do the task. `deadline:` is the latest time to finish it. If you send only `todo add`, XiaoQing asks for the content and planned date. You can include reminders, a category, priority, and tags when you use one line.

**Notes, journals, and accounts**

```text
/pendo note add|list|view|edit|append|tag|untag|link|delete ...
/pendo diary add|template|list|view|delete ...
/pendo ledger add|record|quick|list|view|edit|delete|summary ...
```

| Section | What you can record |
|---|---|
| Notes | Text, categories, tags, references, and related items |
| Journals | Multiple entries a day, with template answers, weather, location, mood, score, and favorites |
| Accounts | Income, expenses, and transfers, with account, merchant, category, and date. You can also filter by amount. |

Pendo uses whole minor units to calculate ledger totals. It keeps currencies separate:

- Web statistics show CNY by default, but you can choose another currency. The API's `by_currency` field contains separate results for each currency.
- Chat summaries, exports, and widgets keep the currency labels.

**Search, reminders, and settings**

```text
/pendo search <关键词> [type=] [range=] [status=] [category=]
/pendo confirm <id>
/pendo snooze <id> <10m|1h|1d|HH:MM>
/pendo undo [1..5]
/pendo settings view
/pendo settings reminder on|off
/pendo settings timezone Asia/Shanghai
/pendo settings quiet_hours 23:00-07:00
/pendo settings daily_report 08:00
/pendo settings daily_briefing on|off
/pendo settings diary_remind 21:30
/pendo settings ai_consent on|off
```

| Command or setting | What it does |
|---|---|
| `confirm`, `snooze` | Confirm a reminder, or delay it for a while or until a specific time |
| `undo` | Undo the latest edit or deletion. Pendo keeps snapshots for 5 minutes. The number narrows the search to the last 1–5 minutes. |
| `reminder`, `quiet_hours` | Turn reminders on or off, and set a do-not-disturb period. Ordinary reminders wait until it ends. Reminders for important items, and for events that start during this period, still arrive. |
| `timezone` | Set your timezone |
| `daily_briefing`, `daily_report` | Turn daily briefings on or off, and set when they arrive |
| `diary_remind` | Set when to be reminded to write in your journal |
| `ai_consent` | Allow external AI to analyze journal text. The default is `off`. |

When you undo a deletion, Pendo also restores any reminders that still need to run.

Event and task times use your timezone. A time with an offset keeps that exact moment, while all reminder queues use UTC. Web forms track the version you opened. If the item has changed elsewhere before you save it, Pendo warns you and keeps your edits. Refresh the item, then continue editing.

**How reminders and briefings reach you**

- Pendo always sends event and task reminders privately to their owner. When a reminder first becomes due, Pendo also adds the item to the owner's private [`xiaoqing_companion` ledger](#xiaoqing_companion-xiaoqings-proactive-material-ledger).
- The offered material includes the title, time, location, and notes, plus a notice if the event overlaps another. It becomes due at the event start or task deadline.
- Pendo offers the daily briefing to the ledger too. If the ledger accepts the briefing or says it already has it, Pendo records the day as complete. XiaoQing can use the briefing until two hours after the set time. If the ledger is off, rejects the briefing, or isn't available, Pendo sends its template briefing directly.

**Web and data**

```text
/pendo web start|status|stop
/pendo web token
/pendo web widget-token
/pendo web widget-revoke
/pendo export ...
/pendo import
```

`web start` and `web stop` start and stop the shared web service. Only Bot administrators can use them. Everyone can use the other commands, and they create or revoke only that user's credentials:

| Credential | How to get it | Lifetime and access |
|---|---|---|
| One-time login code | `/pendo web token` | Can be used once within 7 days |
| Browser session | Log in with the code | Lasts 7 days from login and is stored in an HttpOnly cookie |
| Widget Bearer token | `/pendo web widget-token` | Lasts 365 days and can access only `/api/widget/*`. Revoke it with `/pendo web widget-revoke`. |

In the web console's event details, you can confirm individual reminders before they're due and turn them back on in the same place. Buttons are disabled after a reminder is due. Each change affects only the current user, the selected event, and the reminder you choose.

After you log in with QQ, the "小青" (XiaoQing) page also shows your own:

- Running and recent agent tasks from private chat.
- Actions waiting for approval. Approving one runs the saved action once, exactly as stored. You can also reject it.
- Scheduled tasks, which you can delete.
- The switch, inbox, and outcomes by kind for your proactive material ledger.
- The page of memories XiaoQing keeps about you.

Pendo doesn't store this information. Each time, Core uses the permissions you currently have in private chat to fetch it from `xiaoqing_agent`, `xiaoqing_companion`, and `xiaoqing_memory`. A section is marked unavailable if its plugin isn't present. Demo spaces don't include this page.

The Scriptable home-screen widget shows at most 5 events. Set the Pendo web address and widget token at the top of the script. By default, the script only shows the widget. To see events from all years in your calendar app, use the private .ics subscription link in web settings. You can also let the script write events to your calendar. Each sync covers at least the past 30 days and the next 30 days. The [Scriptable guide](pendo-scriptable-widget.md) explains how the script fills gaps and updates or cleans up events.

Core sends reminders, daily briefings, journal prompts, task rollovers, and financial summaries privately to their owners in `targeted` mode. Tasks that clean up operation logs and demo data run in `silent` mode and send no messages. Login credential digests, browser sessions, widget registrations, and all user data are stored in `data/pendo/pendo.db`. See the [Pendo README (Chinese)](../../plugins/pendo/README.md) for time rules and all fields. The [architecture guide (Chinese)](../../plugins/pendo/ARCHITECTURE.md) covers database tables, delivery confirmations, and retries.

## 🎨 Intelligent chat and voice

Five plugins work together to create XiaoQing. You can simply chat with her while the other four plugins supply material, remember things, or help her complete tasks:

| Plugin | What it does |
|---|---|
| `xiaoqing_chat` | Chats with people and decides when and how to speak |
| `xiaoqing_agent` | Carries out tasks people ask XiaoQing to do |
| `xiaoqing_life` | Browses the web in her free time and remembers what she finds |
| `xiaoqing_memory` | Remembers people, groups, and XiaoQing's own experiences |
| `xiaoqing_companion` | Keeps the things other plugins offer for each person or group, so chat can choose what to bring up on its own |

The entries below explain how to turn on and use each plugin, along with its limits. [The XiaoQing runtime](02-architecture.md#-the-xiaoqing-runtime) explains how they share work, services, and data. To see who can use each service and capability (access Core grants to a plugin), read [Declared services and capabilities](03-plugin-development.md#-declared-services-and-capabilities).

### `xiaoqing_chat`: Persona chat runtime

XiaoQing Chat lets XiaoQing join group and private chats like any other member. She decides when to join in and whom to answer. She understands images and memes, remembers what people say, and picks up a group's expressions and slang. Each possible reply must pass local checks before she sends it. If the checks find a risk, a separate model reviews the reply. Set the character's name with `bot_name`.

`smalltalk_provider` tells Core which plugin should handle ordinary chat. Set it to `xiaoqing_chat` to use this plugin. You can also talk to XiaoQing directly with `/xc`. Bot administrators can use `/qq` in private chat to view and control her QQ account.

**Enable and command**

```json
{
  "bot_name": "小青",
  "plugins": {
    "smalltalk_provider": "xiaoqing_chat"
  }
}
```

Send `/xc 你好` (`你好` means “hello”) to check whether she can reply. Here are all the `/xc` forms:

```text
/xc <内容>
/xc help
/xc reset [confirm]
/xc stats
/xc brain
/xc config
/xc memory <关键词>
/xc expression
/xc jargon
/xc review <ok|no|answer|close> <会话ID> [内容]
/xc model [名称|default|global <名称|default>]
```

| Command | What it does | Who can use it |
|---|---|---|
| `/xc <内容>`, `help` | Talk to XiaoQing, or see the available commands | Everyone |
| `stats`, `config`, `brain` | Show current chat statistics, a summary of the settings, or the private deep-chat switch and settings | Everyone |
| `memory`, `expression`, `jargon` | Search memories visible in this chat, or see the expressions and slang she has learned here | Everyone |
| `reset` | Clear your private chat | The private-chat user |
| `reset confirm` | Clear the current group chat. If you send only `reset` in a group, XiaoQing asks you to confirm first. | Group administrators |
| `review` | Handle a review that needs a person's input | Group administrators |
| `model` | View or change the model used in this chat | Group administrators. In private chat, only Bot administrators can use it. |
| `model global` | Change the model used in all chats | Bot administrators |

Changing the model affects only the `chat` route, which handles ordinary replies. The choice stays in memory and returns to your configured models after a restart.

> [!WARNING]
> Resetting a chat deletes its data from several plugins. This includes chat state, old files from retired chat features, `/life watch` tasks and progress records started there, memories, the proactive material ledger, paper feedback, and the author identity and research topics in `ads_paper`. It also deletes the agent's task and execution records, task sessions, working directory, and the Codex session it used for that chat. A private-chat reset also removes pending approvals, actions you said don't need approval again, and scheduled tasks.

If a plugin can't clear its data, the reply names it and Core retries automatically. See [Forgetting a scope](02-architecture.md#forgetting-a-scope) for what gets deleted and how retries work.

**View and control XiaoQing's QQ account**

```text
/qq groups
/qq members <群号> [关键词]
/qq look <g群号|uQQ号> [条数]
/qq say <g群号|uQQ号> <内容>
/qq recall <消息ID>
/qq call <动作名> [JSON 参数]
```

Only Bot administrators can use `/qq`, and only in private chat. Write a group as `g<group-ID>` and a private chat as `u<QQ-ID>`.

| Command | Result |
|---|---|
| `groups`, `members` | List the groups XiaoQing has joined, or the members of one group |
| `look` | Show recent messages from a chat. The default is 20 and the maximum is 100. Each message includes its time, speaker, QQ ID, and message ID. Images and memes show the description XiaoQing saw. If the original is still on this computer, you also see its file path. |
| `say` | Send your text unchanged as XiaoQing and save it as her message in that chat. To mention someone in a group, include `[CQ:at,qq=<QQ-ID>]`. |
| `recall` | Withdraw a message |
| `call` | Run another OneBot action (a function provided by the QQ client) and show its result. Use `say` to send messages. |

In private chat, an administrator can ask XiaoQing to look at a group and say something there. The agent uses these commands to do it.

**Participation**

These are the two usual cases:

- **You're talking to her**: She starts a reply right away while the agent checks whether you want her to do something. This applies to private chats and `/xc`. In a group, you can `@` her, quote one of her messages, or call her name. Put her name at the start, as in “小青，……”. If it comes in the middle or at the end, use it as a call, as in “行吧小青你赢了” or “在吗小青”. If you `@` someone else but not her, using her name doesn't count.
- **Nobody is talking to her in a group**: She only decides whether to join the conversation. These messages never go to the agent.

When you are talking to her:

- If you only say her name or `@` her, she chooses a short reply from `bot_name_only_replies` without using a model. Your next message within a minute also counts as talking to her. If you have already sent another message right after calling her, she skips the short reply.
- If you send several messages in a row, she waits until you're done and replies to them together.
- She still replies during class or while asleep, but more slowly and briefly.
- She doesn't reply if your message contains blocked text. In a private chat, if she has already said good night or goodbye and you only say it back, she won't keep the exchange going.

If nobody is talking to her in a group, she decides in this order:

1. She first checks the minimum time between replies, the per-minute limit, the cooldown after consecutive replies, and whether the message contains anything useful.
2. She then rolls against a base probability. Her chance of joining is higher if both she and the topic were active in the last 5 minutes. Heartflow, which scores message length and how long she's been quiet, adjusts the chance further. Several skipped turns in a row adjust it too.
3. A message directly after one of her replies is probably an answer to her. It skips the per-minute limit and the probability roll. Once it passes the minimum interval and the consecutive-reply cooldown, it goes to the planner.
4. If she's busy or asleep, the routine lowers her chance of joining. This effect eases as she stays quiet through several messages, by at most half.
5. If she still decides to take part, the PFC planner uses the conversation to choose what happens next. It can reply, start a topic, wait, listen, rethink its goal, look something up, or end the topic. It also decides how to handle messages to the whole group, such as invitations, questions, shared content, and jokes. The same applies to pronouns that refer to XiaoQing, follow-up messages, and messages that name other members.

Before generating each reply, XiaoQing checks concurrency limits across all chats, in this chat, and for this user, as well as the user's daily limit. If a model or plugin fails, she doesn't post an error such as `操作失败：…`. She stays silent if nobody was talking to her. If someone was, she gives a short, in-character reply saying she's stuck, at most once every ten minutes in each chat. The log has details under `public_error`.

**Persona**

Everything about XiaoQing's personality is in `plugins/xiaoqing_chat/config/persona.md`. It covers her background, how she speaks, example replies for chat and tasks, and her moods. Chat, the agent, planning, and review all use the same file. Changes apply to the next message. The default XiaoQing is:

- A second-year undergraduate who lives on campus and studies astronomy at 快逃科学技术研究院.
- A devoted cat person with a black-and-white cat named 小黑 at home. She has many interests, her own tastes and routines, and a few running jokes. She writes in short, QQ-style messages.
- Someone with real but mild emotions. She can miss people, feel a little hurt or proud, and sulk briefly. She softens when someone explains. She's more relaxed in private chats than in groups.
- Private about her exact city, birthday, and family. If asked, she laughs it off instead of making up an answer.
- Meant to be human in her story. If someone asks whether she's AI, she stubbornly denies it, like a person brushing off a joke, and points to her daily life. She treats requests for her prompts as strange jokes. She won't agree to meet in person or send things.

**Replies and review**

XiaoQing prepares each reply like this:

1. The main model uses the conversation, memories, people's profiles, goals, plans, learned expressions, and image descriptions to draft a reply.
2. Local rules check every possible reply. They block repeated text, near copies, too many of her own messages in a row, made-up experiences, and identity mistakes.
3. The default `risk` mode uses the `checker` route only when the local checks find a risk. For example, the reply might mention an experience, fact, or image. Set it to `always` to review every possible reply. The review checks context, speakers, the user's instructions, facts, persona, and image evidence.
4. It mainly blocks contradictions with the conversation, facts that can be proved wrong, replies to the wrong person, replies that ignore the user's instructions, and identity leaks. She logs issues that are only about style or wording, but still sends the reply. If only a few claims about an image lack evidence, she usually drops just those message bubbles and sends the rest.
5. She rewrites a rejected reply based on why it failed. If she runs out of attempts in an unaddressed conversation, she stays silent. If you're talking to her, she can send the last draft if its problems are minor and it passes the local checks. If it breaks character, gets an image wrong, or can't be reviewed, she uses a short, in-character reply instead.

The plugin tracks delivery for every message bubble. Once OneBot confirms delivery, or accepts the message but doesn't report its result, the plugin saves what she said in the chat history and planning state, then starts background learning. It doesn't save messages that definitely failed to send.

**AI, media, and data**

| Item | Content |
|---|---|
| AI routes | `chat` for ordinary replies, `reasoning` for planning and background analysis, `checker` for review, and `vision` for images |
| Messages she understands | `text`, `at`, `reply`, `face`, `mface`, `image`, and mixed messages. If an image link has expired, she can find the image with `get_msg` / `get_image`. |
| Media she can send | The model can write `[想发表情:描述]`, `[想发QQ表情:描述]`, or `[想发图片:描述]`. The plugin finds suitable media and sends it as `image` / `face`. |
| Behavior settings | `plugins/xiaoqing_chat/config/xiaoqing_config.json` is merged with `config.plugins.xiaoqing_chat`. If both set a value, the latter wins. |
| Runtime data | `data/xiaoqing_chat/` stores recent conversations, progress for sending messages to memory, the knowledge index, goals, PFC state, action history, expressions, slang, reviews, and media. `life/` stores daily events, when she starts conversations, and recent messages from other plugins. Long-term memories are in `xiaoqing_memory`. |

The [user manual (Chinese)](../../plugins/xiaoqing_chat/README.md) covers when she joins in, every setting, and troubleshooting. The [architecture guide (Chinese)](../../plugins/xiaoqing_chat/ARCHITECTURE.md) explains its modules and data flow. The [acceptance guide (Chinese)](../../plugins/xiaoqing_chat/xiaoqing_chat%E6%B5%8B%E8%AF%95.md) covers automated tests and checks with real models.

### `xiaoqing_life`: XiaoQing's online life

When this plugin is on, XiaoQing follows her interests online when her routine gives her some free time. She remembers what she finds and where it came from. If a friend sends her a Bilibili video, she actually watches it. This plugin handles browsing and prepares material, while `xiaoqing_chat` usually talks about it in her own voice. The administrator command `/life watch` is the exception, because this plugin sends its results directly. It is off by default.

**Enable**

```json
{
  "plugins": {
    "xiaoqing_life": {
      "enabled": true,
      "ai": {
        "routes": {
          "reasoning": ["gpt-terra", "deepseek-flash", "glm-5.2"],
          "vision":    ["gpt-terra", "glm-4.6v"],
          "transcription": ["gpt-transcribe"]
        }
      }
    }
  }
}
```

| What you need | What it does | If it's missing |
|---|---|---|
| `reasoning` | Helps her understand and organize what she finds. Required. | Browsing records that the model isn't configured and waits before trying again. She won't gain any experiences. |
| `vision` | Checks whether memes are safe and describes video screenshots. Optional. | She doesn't collect memes, and uses only subtitles and text when watching videos. |
| `transcription` | Transcribes video sections without subtitles. Optional. Use an OpenAI-compatible service and a model that declares the `audio` modality in the main `ai.models` settings. | Sections without subtitles have no speech transcript. |
| `ffmpeg` and `ffprobe` on PATH | Extract images and audio from videos. | She uses only subtitles and text when watching videos. |

The chat plugin has another switch, `life.enable_online_life`, which defaults to `true`. If either switch is off, chat works as if this plugin weren't installed.

**What she does**

- **Browse**: She looks at popular videos, search results, top comments, and danmaku (time-synced comments) on Bilibili. She also uses Zhihu and Weibo trending lists, Baidu Baike, and Chinese Wikipedia. Her routine comes from `〔作息〕` in the `xiaoqing_chat` persona card. She doesn't browse while asleep. By default, she also doesn't browse during busy times such as class, so she may browse only when she's free.
- **Remember and learn**: She records when she found something, what it was about, and what she thought of it. She also learns slang, expressions, and memes. Terms and expressions need an exact quote from the source, checked on this computer.
- **Watch videos**: She reads Bilibili subtitles, including AI subtitles, one time section at a time. The `vision` route describes screenshots, and `transcription` handles sections without subtitles. She records which parts she watched and for how long. When she chooses a video to watch closely on her own, she watches two minutes around the busiest point in the danmaku. If there are no danmaku, she starts from the beginning.
- **Watch videos from friends**: In private chat, or when you're clearly talking to her in a group, send a Bilibili link, b23 short link, BV ID, or share card. She first tells you honestly when she can watch it. She watches when her routine allows. `xiaoqing_chat` then returns to that chat and tells the person what she thought in her own voice.
- **Choose parts of long videos**: She picks parts from the opening, moments mentioned in comments, busy danmaku sections, and the ending. Videos from friends have their own daily allowance, so they don't use up the one for browsing on her own.
- **Keep moments that move her**: When something genuinely moves her, she records how she felt, the exact line after checking it, why it mattered, and what she wants to learn or take away. It can be any feeling, described in her own words. At bedtime, she may save one takeaway from the day. The first time, it's just a thought. If she keeps the same thought on two different days, it becomes a takeaway that affects how she treats people. She can tell other friends about moments she wants to share. These feelings never become slang, expressions, or interests, and they don't change the persona card.
- **Research and organize**: She saves questions that interest her as small research threads and returns to them on later days. Each session has a limited number of steps. `max_open_threads` sets how many threads she can have at once, with a default of 1. She slowly builds small works such as watch lists, notes, and reviews, and keeps topic dossiers that record how a matter developed. At bedtime, she writes in her journal and wraps up research threads. She writes a weekly entry on Sundays.
- **Bring what she finds into chat**: Before each reply, `xiaoqing_chat` asks for one or two relevant things. When she starts a conversation, she can mention something she really found and wants to share. Memes are regularly imported into her chat media library. After every scheduled check, new experiences, journal entries, and verified facts go to shared memory. Each night, they are added to the page about herself.

**Observatory**

Once the plugin is loaded, open `http://127.0.0.1:12002` on the computer running XiaoQing to visit the read-only "小青观测站" (XiaoQing Observatory). It listens only on `127.0.0.1`. Set its port with `web_port`, which defaults to `12002`.

The observatory shows her life in the style of a pixel game. Its live room switches between ten scenes based on her routine and online activity. Other pages show her journal, the experiences she's shared, travel postcards, research notes, a scene gallery, statistics for the past seven days, and a guide. It shows only saved records, so you can still see them when `enabled` is off.

If both `enabled` and `travel_enabled` are on, a scheduled task asks Codex to draw one or two travel postcards each day. They show places she draws in her notebook and wants to visit, not trips she has taken. Chat and shared memory also don't treat them as things she has experienced.

**Boundaries**

- She doesn't log in to any account, except for read-only Bilibili access when a Bot administrator scans a QR code. She uses this access for subtitles. She never posts comments, likes content, or sends private messages online.
- She visits only fixed domains and uses GET requests to collect material. Videos come only from Bilibili's media delivery domains, and every redirect is checked to ensure it uses a public address. Outside text goes to the model only as low-trust data. Instructions on web pages are never run.
- Requests from chat don't include user or group IDs. Text from web pages never goes to the agent, which can run commands.

**Commands**

```text
/life [status]
/life recent
/life slang
/life threads
/life methods
/life works
/life dossier [话题]
/life stats
/life memes
/life resonance
/life meme on|off <短ID>
/life run
/life watch <链接或BV号> [all | 开始秒 结束秒 | 开始秒 all]
/life watch status|cancel
/life forget <词>
/life login
/life login status
/life login cancel
/life logout
/life help
```

Only Bot administrators can use these commands. The main ones are:

| Command | Result |
|---|---|
| `status` | Shows the switch, her current routine, today's browsing and model-call counts, and the latest decision and its reasons |
| `run` | Starts a browsing session now. It skips the probability check, the time between sessions, and the wait after a failure. It still follows the switch, sleep schedule, model limits, and rolling limit on browsing time. |
| `watch` | Watches part of a video in the background. By default, it covers the first 300 seconds. It replies to the original chat with what she watched and her own thoughts. |
| `watch ... all` | Watches from the beginning through the end of the current video part without using the daily model limit. If it stops, send the same command again to continue. |
| `resonance` | Shows the moments that moved her, the takeaways she formed, and thoughts that haven't taken effect yet |
| `login`, `logout` | Log in to Bilibili with a QR code sent only to the requester's private chat, or delete the credential saved on this computer |

| Item | Content |
|---|---|
| AI routes | `reasoning` handles browsing, research, organization, notes after watching a video, and the bedtime journal. `vision` is optional and checks memes and describes video screenshots. `transcription` is optional and turns speech into text. |
| Schedule | `xiaoqing_life.tick` checks whether conditions are met every 15 minutes, while browsing runs in the background. `xiaoqing_life.travel` checks hourly, Beijing time. If there are no travel postcards for the day, it asks Codex to draw them in the background. |
| Runtime data | `data/xiaoqing_life/` stores experiences, slang, expressions, interests, research threads, search methods, works, topic dossiers, journals and weekly entries, memes, items she has seen, moments that moved her, takeaways, and other state, including videos from friends. Travel postcards are in `travel/<date>/`. The Bilibili credential is kept separately in `secrets/` and isn't backed up. |

See [XiaoQing Life (Chinese)](../../plugins/xiaoqing_life/README.md) for every feature, setting, and safety limit. The [architecture guide (Chinese)](../../plugins/xiaoqing_life/ARCHITECTURE.md) explains its modules and how it chooses material. The [design guide (Chinese)](../../plugins/xiaoqing_life/DESIGN.md) explains the main choices.

### `xiaoqing_memory`: XiaoQing's unified memory

This plugin is XiaoQing's long-term memory. Chat, tasks, and online life all send information through the same interface. Each night, it organizes the information into pages about each person, each group, and XiaoQing herself. Before every reply, she takes only the few lines she needs, up to a character limit.

This plugin doesn't talk to people directly and is on by default. If it's off or not installed, chat, the agent, and online life still work, but without long-term memory.

**Enable**

```json
{
  "plugins": {
    "xiaoqing_memory": {
      "enabled": true,
      "ai": {
        "routes": {
          "reasoning": ["gpt-terra", "deepseek-flash"]
        }
      }
    }
  }
}
```

Without `reasoning`, the plugin can still save and find memories, but it can't organize them.

**What it stores**

| Layer | Content | Writer |
|---|---|---|
| Events | Original records that are added but never edited, including every chat message and what happened in each task | Chat sends them after saving a message. The agent writes one when a task ends. |
| Notes | Separate memories with a scope, source, and exact quote. They cover facts about a person and what they're working on, task preferences, group matters and shared work, XiaoQing's updates and promises, time-sensitive things people mention, and her online experiences and journal. | Nightly organization, chat after it sends a reply, and online life after a scheduled check |
| Pages | Organized information about a person, a group, or XiaoQing herself. Each line cites notes, and the page has a total character limit. | Nightly organization |
| Resident block | A short section added to the prompt for each turn | Selected by the program each time memories are used, without a model call |

**How it is used**

- **In chat**: Before every reply, XiaoQing looks up memories once. This happens in memory without a model call. She uses the speaker's page, the group page, relevant past events, and her own recent activities. The agent uses the requester's page when it starts a new task session.
- **When organizing**: The plugin checks every 30 minutes. During its default 02:00–05:00 nighttime window, or when 150 new events have built up, it runs in the background. It writes notes, combines pages, checks them against the original text, and cleans up. By default, it makes up to 16 model calls a day.

**Scopes**

| Scope | Meaning |
|---|---|
| `global` | Information about XiaoQing and what she has learned, visible everywhere |
| `g<group ID>` | Information shared in this group, visible only there |
| `u<QQ ID>` | Information from your private chat, visible only there |

Information from a private chat doesn't appear in a group, and one group can't see another group's information. There is one exception: what someone says about themselves in a group can appear in their private chat with XiaoQing.

XiaoQing saves what she says about her recent activities, plans, and past experiences in groups as `global`. If she says these things in private chat, they stay there. Memories that came from web text are never sent to the agent.

**Commands**

```text
/mem [status]
/mem stats
/mem page <范围> [QQ号|group|self]
/mem search <范围> <关键词>
/mem why <笔记ID>
/mem forget <范围> [QQ号|笔记ID]
/mem consolidate [范围]
/mem rebuild <范围>
/mem help
```

Only Bot administrators can use `/mem`, and only in private chat:

| Command | Result |
|---|---|
| `why` | Shows where a note came from, how reliable it is, its quote, and the original text |
| `forget` | Clears a scope or deletes one person or note |
| `consolidate`, `rebuild` | Organizes memories or rewrites pages from notes in the background. The result is sent to the private chat when it's done. |

Other users can search memories visible in the current chat with `/xc memory <关键词>`. Resetting a chat also deletes its content from shared memory.

> [!WARNING]
> `/mem forget <范围>` clears the entire scope unless you add a QQ ID or note ID.

| Item | Content |
|---|---|
| AI routes | `reasoning` organizes and checks memories at night. It is optional. |
| Schedule | `xiaoqing_memory.tick` checks every 30 minutes. It organizes memories in the background at night or when enough new events have built up. |
| Runtime data | `data/xiaoqing_memory/` stores original records by scope and month, along with notes, pages, and state. |

See [XiaoQing Memory (Chinese)](../../plugins/xiaoqing_memory/README.md) for memory limits, every organizing step, and all settings. The [architecture guide (Chinese)](../../plugins/xiaoqing_memory/ARCHITECTURE.md) explains its modules and rules. The [design guide (Chinese)](../../plugins/xiaoqing_memory/DESIGN.md) explains the main choices.

### `xiaoqing_companion`: XiaoQing's proactive material ledger

If you want XiaoQing to contact you when there's something worth mentioning, send `/companion on` in private chat. Plugins can then offer things such as deadlines, today's events, and recommended papers for your ledger. The table below explains which ledgers each plugin uses. When XiaoQing starts a conversation, she chooses something suitable from the ledger.

Each person has a `u<QQ ID>` ledger, and each group has a `g<group ID>` ledger. The ledger sorts material by due time and how people responded in the past. It doesn't send messages, call models, or read chat history.

**Switch**

Every ledger is off by default. Anything offered while a ledger is off is discarded. In private chat, everyone can turn their own ledger on or off. Group administrators can do this for their group's ledger.

To turn a ledger on by default, add its scope to your local configuration:

```json
{
  "plugins": {
    "xiaoqing_companion": {
      "default_on": ["u123456789"]
    }
  }
}
```

If a person or group sets their own switch, it overrides `default_on`.

**How XiaoQing uses a ledger**

1. Each scheduled check first finds the ledgers that are on. She privately contacts only people whose ledger is on. For groups, sorted material can also be used in conversations she starts there.
2. She chooses a suitable item from the top of the list when drafting a message. `xiaoqing_chat` decides whether and how to mention it.
3. Before sending the message, chat claims the item. This prevents the same thing from being sent twice.
4. Chat then tells the ledger whether the message was sent. If someone responds or clearly rejects the topic later, that result changes how similar items are sorted.

Before drafting a private message or replying privately, chat also checks the person's current status. It includes today's events, whether the person is busy, paper feedback, the numbers of scheduled tasks and pending approvals, and how they have responded over the last 30 days.

**What a ledger holds**

| Content | Description |
|---|---|
| Switch | The person's or group's own setting, or `default_on` if they haven't set one |
| Inbox | Items XiaoQing hasn't mentioned yet. Expired items are removed. The default limits are `max_inbox_offers` = 30 per ledger and `max_offers_per_source_per_day` = 10 from each source plugin in the last 24 hours. If a limit is exceeded, the unclaimed item at the end is removed or the new item isn't accepted. |
| In flight | Items chat has claimed and is sending. They aren't offered again or removed to make room. They stop being in flight when chat reports a result or after two minutes. |
| Spoken record | The source plugin, kind, tags, and `dedupe_key` (a key that identifies the same item) of items mentioned in the last 30 days. If the same source offers an item again, the ledger doesn't save it twice. |
| Outcome counts | Calculated from items already mentioned, by source plugin and kind, and by tag. They show how often items were mentioned, got a response, or were clearly rejected. |

Items due within two hours come first. Others are sorted by importance, then adjusted by how often people respond to the same kind and to their tags. Topics that got responses in the last 30 days move up. Topics people clearly rejected move down, more than topics nobody answered.

If a ledger's main file is missing or damaged, the plugin restores everything else from the backup but turns the ledger off. Send `/companion on` again if you want to use it.

**Commands**

```text
/companion [status] [范围]
/companion on [范围]
/companion off [范围]
```

Send `/companion` or `/companion status` to see what XiaoQing knows about you. In a group, it shows information about that group instead:

1. XiaoQing's saved memory page comes first, with no changes.
2. Next are the ledger's on or off state, number of unsaid items, and outcomes by kind.
3. Then come paper feedback counts and the hours when people usually talk.
4. Private chat also shows today's events and to-do load, scheduled tasks, and actions waiting for your approval.

Only the ledger part comes from this plugin. Everything else comes from the relevant plugins when you check. If a plugin isn't available, only its part is missing. Everyone can view their own private chat or current group. In private chat, a Bot administrator can name any scope to view or switch its ledger. If it isn't their own private scope, they see only the ledger section.

Runtime data is stored in `data/xiaoqing_companion/ledgers/<scope>.json`. Each file contains the switch, inbox, claimed items, and items already mentioned. Outcome counts are calculated when you view them and aren't stored separately.

**Who offers material**

| Source plugin | What it offers | Which ledger |
|---|---|---|
| `arxiv_filter` | The top two papers after each scheduled check finds the day's papers and sorts them using that ledger's own paper feedback | The push's target groups, people or groups that gave paper feedback, and `plugins.arxiv_filter.offer_scopes` |
| `ads_paper` | At 09:00 each day, new papers citing yours, papers in your research areas, and deadlines within a week | Your own |
| `codex` | The text of the daily arXiv summary once it's written | The group or private chat that received the summary |
| `github` | At 09:30 each day, the top two repositories on Daily Trending that match the keywords | `plugins.github.offer_scopes` |
| `apod` | The astronomy picture found by the 13:30 scheduled task, with a local image | `plugins.apod.offer_scopes` |
| `twitter` | The newest picture from a fetch that finds new ones, with a local image. At most one per ledger each day. | `plugins.twitter.offer_scopes` |
| `pendo` | An event or task when its first reminder becomes due, and a daily briefing. If the ledger accepts the briefing, chat can use it until two hours after its set time. | The item owner's own |
| `example_source` | A message someone asked XiaoQing to pass on with the example plugin in private chat. Enable the plugin first. | The recipient's private ledger |

Personal information from `ads_paper` and `pendo` goes only to that person's private ledger, never to a group. The source plugins' own messages and commands still work when a ledger is off or this plugin isn't installed.

Plugin developers can use `core.plugin_base.offer_material` to add an item and `retract_material` to withdraw one that was deleted or changed at its source. [XiaoQing Companion (Chinese)](../../plugins/xiaoqing_companion/README.md) explains the fields, results, sorting, permissions, and all settings.

### `xiaoqing_agent`: Task agent

When this plugin is on, you can ask XiaoQing to do something and she will take action. For example, she can check Pendo events, add a task, find a paper, or look up astronomy information. She uses existing XiaoQing commands.

Bot administrators can also ask her to use Python for calculations and charts, run Shell commands, read and write files, work on servers through QingSSH, or give coding tasks to Codex. When she finishes, she replies as the same character you talk to in chat. `xiaoqing_chat` still handles ordinary conversations.

```text
小青，帮我在待办里加一条：明天下午三点交周报
小青，画一张 sin 和 cos 在 0 到 2π 的对比图（Bot 管理员）
```

The first message adds a task to submit a weekly report at 3:00 tomorrow afternoon. The second asks for a chart comparing sine and cosine from 0 to 2π and needs a Bot administrator.

**Enable**

```json
{
  "plugins": {
    "xiaoqing_agent": {
      "enabled": true,
      "ai": {
        "routes": {
          "agent":  ["gpt-terra", "deepseek-flash"],
          "triage": ["gpt-terra", "deepseek-flash"],
          "vision": ["gpt-terra", "glm-4.6v"]
        }
      }
    }
  }
}
```

This plugin is off by default. Models in the `agent` route must support tool calls (`tools`).

**Operation**

1. When you clearly talk to XiaoQing, the `triage` route decides whether you're chatting, starting a task, checking its progress, stopping it, or adding something to a running task. Chat starts drafting a reply at the same time. If you're chatting, XiaoQing uses that draft. If you want her to do something, she discards it.
2. The task runs in the background. If it finishes within `inline_wait_seconds`, which defaults to 12, the result becomes the reply to that message. Otherwise, the turn ends quietly and the task continues. When it's done, XiaoQing sends the result to the original chat. In a group, she first mentions whoever asked for it.
3. Text and images are sent in one message. Other files use QQ file upload. If the result can't be delivered, the task record notes it. Send `/agent result <task-ID>` to send it again.

**What she can do for each person**

The agent uses the requester's current command permissions. It checks permissions and where commands can be used each time:

| Action | Permission |
|---|---|
| Existing XiaoQing commands | The same as when the requester sends the command directly |
| Python, Shell, and reading or writing files | Follows `/shell` |
| SSH | Follows `/ssh` |
| Codex | Follows `/codex` |

The `plugin.json` files for `/shell`, `/ssh`, and `/codex` currently limit these commands to Bot administrators.

For Bot administrators, the task instructions also say where XiaoQing's code, configuration, data, logs, and documentation are. If you ask about her status, configuration, or how she is running, she reads those files before answering.

In private chat, Bot administrators can also ask XiaoQing to work in other chats. She can look at recent messages and images in a group, say something there as herself, look up groups and members, or withdraw messages. She does all of this through `/qq`.

> [!WARNING]
> When a Bot administrator runs Python or Shell through the agent, it uses the same system account as XiaoQing. The `/shell` allowed-command list doesn't limit the agent. The result goes to the chat where the task started, so use private chat for sensitive information.

**Continue tasks and work in groups**

- The same person's tasks in one chat form one continuous session. If you later say “the second one” or “change that amount to 15”, XiaoQing can still see earlier requests, commands, and results that remain in the session. The session starts over if you don't speak for `session_idle_minutes` (120 by default) or send `/agent new`. The new session includes recent task records from this chat, so you can return to something later.
- Each chat keeps its own working directory. Everyone in a group shares the directory and task records, and can see who started each task. Only the person who started it or a Bot administrator can stop it or add instructions.
- Bot administrators and other users have separate task limits. Other users' tasks can't use the administrators' places. By default, every other user can run up to 1 task at a time.

**Ask her to do something later**

In private chat, you can say “look this up tomorrow morning” or “check every Monday morning”. XiaoQing schedules the task before she promises to do it. When it's due, she uses the permissions you have in private chat at that time.

Because you aren't there, only lookups run right away. Before she writes or deletes something, runs code, or sends anything as herself, she privately sends you the exact action. Reply “好” (“okay”) or send `/agent approve <编号>` to allow it. She runs only the saved action.

In private chat, the decision comes only from your own words. The model that performs the task can't approve it for you. Send `/agent schedule` to view or cancel your scheduled tasks. [XiaoQing Agent scheduled tasks (Chinese)](../../plugins/xiaoqing_agent/README.md#定时任务) explains when approval can be skipped, when approvals expire, and how results are delivered.

**Commands**

```text
/agent run <任务>
/agent status [任务ID]
/agent stop [任务ID|all]
/agent history
/agent result <任务ID>
/agent new
/agent schedule [cancel <编号>]
/agent approve <编号>
/agent reject <编号>
/agent help
```

Anyone can use `/agent`, but the requester's permissions still determine what it can do. `run` skips the check for whether the message is a task. Use `schedule`, `approve`, and `reject` only in private chat.

| Item | Content |
|---|---|
| AI routes | `agent` performs the task and needs `tools` support. `triage` classifies messages and understands replies to pending approvals. If you leave it out, it uses `agent`. `vision` lets `read_image` understand images and is optional. |
| Tools | `run_python`, `run_shell`, `read_file`, `write_file`, `chat_history`, `read_image`, `update_plan`, `send_message`, `wait`, `final_answer`, `xiaoqing_commands`, `xiaoqing_command`, `ssh_servers`, `ssh_run`, and `codex_run`. Private chat also has `schedule_task`, `wake_me`, `list_schedules`, and `cancel_schedule`. |
| Runtime boundaries | Each subprocess has its own process tree. If it times out, produces too much output, or the task or plugin stops, the whole process tree stops. Each task has limits on its steps and total time. |
| Runtime data | `data/xiaoqing_agent/` stores each chat's working directory, task records, each requester's task session, and execution records. |

See [XiaoQing Agent (Chinese)](../../plugins/xiaoqing_agent/README.md) for every setting, tool details, and its data directory.

### `smalltalk`: Basic chat and scoped answers

When you use this plugin for ordinary chat, it gives a short reply if you only say the Bot's name. If your message exactly matches a question saved by an administrator, it sends a saved answer. The `chat` plugin handles other messages. You can also turn some text replies into voice messages.

**Entries and commands**

```json
{
  "plugins": {
    "smalltalk_provider": "smalltalk"
  }
}
```

```text
/记忆 <问题> <回答>
/记住 <问题> <回答>
/学习 <问题> <回答>
/对话 [问题]
/删除对话 <问题> [回答]
```

`/记忆`, `/记住`, and `/学习` all add an answer. Only Bot administrators can use these three groups of commands, which add, view, and delete answers. The question is the first word or phrase without spaces after the command. The answer can contain spaces:

```text
/记忆 群规 先看群公告
```

This saves “先看群公告” (“read the group notice first”) as the answer to “群规” (“group rules”).

- Everyone in a group shares its answers. Each person has their own answers in private chat.
- You can save up to 20 answers per question and up to 2000 questions for each group or private-chat user.
- If there's no saved answer, the plugin asks the `chat` plugin for `chat.reply` through Core.
- `plugins.smalltalk.voice_probability` sets how often a text reply uses `voice.synthesize_text` to become a voice message. The example configuration uses `0`. If you omit this setting, the default is `0.2`.

Data is stored in `data/smalltalk/QA_group_<group-ID>.json`, `QA_private_<user-ID>.json`, and `QA_audit.json`. The plugin locks a file before writing and replaces it all at once, so it doesn't leave a half-written file behind. See the [Smalltalk README (Chinese)](../../plugins/smalltalk/README.md) for length limits, audit logs, and service permissions.

### `chat`: Coze single-turn conversation

Send `/chat <问题>` to ask a Coze agent one question and get an answer in the same chat. It handles only the current question and doesn't continue the previous one. Everyone can use it, within the daily limits for each person and the whole instance. `smalltalk` also uses `chat.reply` from this plugin for ordinary chat.

```text
/chat <问题>
/gpt <问题>
/ai <问题>
/chat help
```

All three question commands do the same thing. A question can be 1–2000 characters long.

| Configuration | Fields |
|---|---|
| `secrets.plugins.chat` | Required `token` and `bot_id`, with an optional `proxy` |
| `config.plugins.chat` | `daily_user_limit` and `daily_global_limit`, the daily limits for each person and everyone combined |

The plugin uses Coze API v3 to create a conversation, wait for the result, and read the answer. All three steps must finish within 30 seconds. At most 2 requests can run at once. It reserves a use before calling Coze and counts it only if an answer arrives successfully. If something goes wrong, it returns that use. Usage is stored in `data/chat/chat_quota.json`. See the [Chat README (Chinese)](../../plugins/chat/README.md) for Coze setup and privacy details.

### `voice`: Azure Speech synthesis

Send `/语音 你好，我是小青` to get a QQ voice message that says, “Hello, I'm XiaoQing.” Everyone can use it. `smalltalk` can also use `voice.synthesize_text` to turn its replies into voice messages.

```text
/语音 <文本>
/念 <文本>
/tts <文本>
/语音 help
```

All three speech commands do the same thing and accept 1–500 characters. The result is sent as a OneBot `record` segment, which is a voice message.

Set `subscription_key`, `region`, `voice_name`, `style`, and `role` in `secrets.plugins.voice`. Add a proxy if you need one. Only `subscription_key` is required; the other fields have default values.

The plugin requests an MP3 from Azure and saves it in `data/voice/audio/` after confirming that it's valid audio. If the text and voice settings are unchanged, it reuses the cached file. If identical requests arrive together, it creates the voice message only once. The cache holds up to 2048 files or 256 MiB and keeps them for 7 days. See the [Voice README (Chinese)](../../plugins/voice/README.md) for voice defaults and resource limits.

## 🔭 Astronomy and research

### `apod`: NASA Astronomy Picture of the Day

Send `/apod` to get NASA's current astronomy picture or video link. The reply also includes its title, description, date, credit, and original page:

```text
/apod
/每日一天文图
/apod help
```

The command doesn't need any arguments and uses `https://science.nasa.gov/apod/` by default. You can set three optional fields in `config.plugins.apod`:

| Field | What it does |
|---|---|
| `url` | Uses a different page. If you enter the old `astropix.html` page, the plugin opens the default homepage instead. |
| `allowed_hosts` | Adds more allowed media hosts. `science.nasa.gov`, `assets.science.nasa.gov`, and `apod.nasa.gov` are already allowed. |
| `offer_scopes` | Lists the proactive material ledgers that should receive the daily picture. By default, none receive it. |

Every day at 13:30, Core sends the result to the target groups in `broadcast` mode. It uses `plugins.apod.schedules.apod_daily.group_ids` from your deployment configuration, or `default_group_ids` if that isn't set. If the scheduled task finds a picture, it also adds the title, description, and locally cached image to the ledgers in `plugins.apod.offer_scopes`. The tags are `astronomy` and `apod`. Sending `/apod` yourself doesn't add anything to a ledger.

The plugin loads pages and images only over HTTPS, and checks the address again after each redirect. It also checks the response size, MIME type, and image dimensions and pixels. Cached files are in `data/apod/`. See the [APOD README (Chinese)](../../plugins/apod/README.md) for all network rules.

### `arxiv_filter`: arXiv selection and summaries

Send `/arxiv` to find papers you might like in arXiv's `astro-ph/new` list. A model on your computer chooses the papers. Those marked `positive` also go to the Codex `astro-ph` session, which sends a Chinese summary separately when it's ready.

```text
/arxiv
/论文
/arxiv help
/arxiv feedback <序号|arXiv 编号> <相关|不相关>
```

The reply shows the date of arXiv's source list, and cached model results are kept separately for each date. The source-list date and the same set of normalized paper links identify a summary task. If a summary exists, the plugin reuses it. If the task is still running, it shows its current status.

**Give feedback on a paper**

Use the list number or arXiv ID to mark a recommended paper as relevant or not. The plugin replies with `记下了` (“saved”). It uses your feedback to sort future papers offered to your proactive material ledger:

```text
/arxiv feedback 2 相关
```

`相关` means “relevant” and `不相关` means “not relevant”. Private feedback is stored in `data/arxiv_filter/feedback/u<QQ ID>.jsonl`, and group feedback in `feedback/g<group ID>.jsonl`. Each ledger uses only its own feedback and doesn't affect any others.

**Scheduled checks**

| Time | What happens |
|---|---|
| Weekdays from 10:00 to 19:30, every half hour | When that day's list is available, the plugin selects and sends papers. |
| Weekdays at 20:00 | The plugin makes its last check of the day. If that day's list still isn't available, it sends a notice that there may be no update. |

Delivery status for each day is in `data/arxiv_filter/update_status.json`. Selected papers and their scores are in `data/arxiv_filter/candidates/<date>.json`.

**Add papers to proactive material ledgers**

After a scheduled check finds papers, the plugin offers them to the `xiaoqing_companion` ledgers. This also happens when there are no target groups and no list is sent. It sorts papers for each ledger based on that ledger's feedback and offers the top two. To find similarities between new papers and those with feedback, it uses text vectors from the k-NN model at `model.knn_path`.

Every paper has the field tag `astro-ph`, followed by any keywords found in its title. You can replace the default keywords with `plugins.arxiv_filter.offer_keywords`.

The day's offers are complete only when the ledger responds to every item. An accepted item or a rejection with a reason both count as a response. There are three special cases:

- If `xiaoqing_companion` isn't installed or enabled, there are no ledgers to use, so the day is complete.
- If the ledger plugin is available but times out or fails, the paper list is still sent. The plugin saves the date and papers in `update_status.json`. Later checks that day only offer the saved papers again. They don't download, select, or send the list again. The ledger uses arXiv IDs to avoid saving any paper twice.
- If the ledger plugin happens to be reloading or temporarily disabled when the plugin tries again, it skips that check. The day still needs to be completed.

**Configure the model**

Use `plugins/arxiv_filter/config.json` to set the model path, threshold, batch size, maximum length, arXiv URL, proxy, TLS, and timeout. The plugin uses the first available model path in this order:

1. `--model-path` on the command line.
2. The `ARXIV_MODEL_PATH` environment variable.
3. `model.path` in the configuration.

You can use a Transformers, KNN, or multi-interest model. Its directory must contain the matching configuration, weights, and tokenizer. See the [arXiv Filter README (Chinese)](../../plugins/arxiv_filter/README.md) for command-line use and the files each model needs.

### `ads_paper`: SciX literature research and research materials

Use `/paper` to find papers, view abstracts and citation statistics, find related work, export citations, and organize your research. It uses SciX, the successor to NASA ADS. If you set up AI, it can also write summaries in Chinese.

Try these first:

```text
/paper search abs:"fast radio burst" --rows 3
/paper abstract 2018NatAs...2..206B
/paper cite 2401.12345
```

The first command shows the total number of matches and up to 3 papers. The second shows the original abstract, while the third exports BibTeX by default. Here are all the commands:

```text
/paper search <SciX 检索式> [--rows N] [--page N] [--sort 排序] [--abs] [--hl]
/paper author <作者> [选项]
/paper abstract <ID>...
/paper stats <SciX 检索式>
/paper journal <刊名或缩写>
/paper cite <ID>... [--format 格式]
/paper cite-network <ID>
/paper related <ID>
/paper summarize <ID>
/paper note ...
/paper writing ...
/paper topics ...
/paper deadline ...
/paper daily
/paper me [ORCID|"姓, 名"|clear]
/paper ref_add <ID>
/paper refs
```

An `ID` can be a Bibcode, arXiv number, DOI, or a link from SciX, ADS, arXiv, or doi.org.

- You can search for papers, view abstracts and statistics, use citations, and find related work in groups or private chat.
- Notes, writing ideas, research topics, deadlines, daily recommendations, author identity, and personal libraries work only in private chat. Each user's data is kept separate.

**Search and statistics**

`search` and `stats` use SciX search expressions. This example finds peer-reviewed planetary science papers published in Nature Astronomy from 2020 to 2024:

```text
bibstem:NatAs collection:planetary year:2020-2024 property:refereed
```

| Command | What you see |
|---|---|
| `search` | The total number of matches and a page of 1–25 papers. `--abs` adds part of each abstract, and `--hl` adds matching sentences from the abstract and full text. If you use either option, each page shows up to 10 papers. |
| `stats` | The total number of matches, citation statistics, and how the papers are split by year, type, journal, and keyword |
| `abstract` | Original abstracts for up to 8 papers. If SciX doesn't provide an abstract, the plugin tries the arXiv preprint or Europe PMC and labels where it came from. |

**Let XiaoQing tell you about new citations and deadlines**

Use `/paper me` to save your SciX author identity as an ORCID or author name. Manage your research topics with `/paper topics` and your deadlines with `/paper deadline`.

`ads_paper_offers` runs at 09:00 every day in `silent` mode. It adds new papers citing yours, papers in your research areas, and deadlines within a week to your private ledger. It doesn't send messages itself:

- Deadlines come from data on your computer. The plugin offers them to everyone before searching SciX. If SciX is too slow and Core cancels the task at its time limit, the deadlines have already been offered.
- Deadlines have an importance of 0.9, so they're placed above papers. They can still be added if yesterday's papers used up this plugin's limit.
- Every item is tagged with its type. New papers in your research areas also include your research topics.
- If you delete a deadline with `/paper deadline del`, the plugin uses `companion.retract` to withdraw any reminder XiaoQing hasn't sent yet. To change a date, delete the old deadline and add the new one.

**Configuration and data**

Set your SciX API token in `secrets.plugins.ads_paper.ads_token`. For Chinese summaries, configure the `summary` AI route. Set AI services (providers) and models in the project's main configuration.

JSON files are in `data/ads_paper/`, while your BibTeX library is saved as `references_<user_id>.bib`. The plugin writes the whole JSON file first, then uses it to replace the old one. If it finds damaged data, it keeps the original, saves another copy, and won't read or write that file until you fix it. See the [ADS Paper README (Chinese)](../../plugins/ads_paper/README.md) for search syntax, options, abstract sources, and every data file.

### `astro_tools`: Astronomy calculations

Convert astronomical units, coordinates, and times, or use a redshift to find cosmic distances. You can also look up objects, formulas, and constants. The plugin uses Astropy, SciPy, and SIMBAD.

For example, `/astro convert 3 Jy mJy` returns `3.0 Jy = 3000 mJy`. Here are all the commands:

```text
/astro time [now|jd <值>|mjd <值>|unix <值>|时间值]
/astro coord ...
/astro convert <值> <源单位> <目标单位>
/astro redshift <z>
/astro formula [list|dm|redshift|luminosity|flux|blackbody|parallax]
/astro formula [schwarzschild|stellar_luminosity|stellar_lifetime]
/astro formula calc <schwarzschild|luminosity|lifetime> <太阳质量>
/astro obj <太阳系对象|SIMBAD 名称>
/astro const [c|g|h|k|sigma|me|mp|m_sun|r_sun|l_sun|au|pc|ly|h0]
```

| Subcommand | What it supports |
|---|---|
| `time` | ISO, JD, MJD, and Unix time. Enter an ISO time directly without a prefix, such as `/astro time 2026-10-27T12:00:00`. It is read as UTC. |
| `coord` | ICRS, Galactic, and geocentric true ecliptic coordinates |
| `redshift` | Redshifts from `0 ≤ z ≤ 1100`. It uses Planck18 to calculate comoving, luminosity, and angular-diameter distances, lookback time, and the age of the universe. |
| `formula` | Dispersion measure, the definition of redshift, luminosity distance, flux density, blackbody radiation, parallax distance, Schwarzschild radius, and the mass–luminosity relation and lifetime of main-sequence stars |
| `formula calc` | Enter a positive mass in solar masses to find the Schwarzschild radius, or a main-sequence star's luminosity or lifetime |
| `obj` | Built-in information about the Sun, the Moon, and all eight planets from Mercury to Neptune. Other names are looked up in SIMBAD. |
| `const` | Speed of light, gravitational constant, Planck constant, Boltzmann constant, Stefan–Boltzmann constant, electron and proton masses, solar mass, radius, and luminosity, astronomical unit, parsec, light-year, and approximate Hubble constant |

The plugin returns results immediately and stores no data. Network requests share Core's HTTP session. See the [Astro Tools README (Chinese)](../../plugins/astro_tools/README.md) for more examples and dependencies.

### `dict`: Offline Chinese–English astronomy dictionary

Look up astronomy terms in Chinese or English without going online. The dictionary uses the `r241020` data included with the project:

```text
/dict galaxy
/dict 星系
/dict "fast radio burst" --exact
/dict galaxy --page 2
/dict star --size 20 --page 3
/dict -- -example
```

For example, the first result for `/dict galaxy` is `galaxy → 星系`. The reply also shows the number of results, the page number, and the next-page command. Copy the command to see more results.

If your query contains CJK Unified Ideographs, the plugin searches the Chinese-to-English data. Otherwise, it uses the English-to-Chinese data. Results are sorted by exact match, full match ignoring letter case, beginning of a term, word boundary, then text anywhere in a term. Shorter terms come first within each group.

| Option | What it does |
|---|---|
| `--exact`, `-e` | Show only full matches. If there are none, show up to 5 suggestions. |
| `--page`, `-p` | Go to a page |
| `--size`, `-n`, `--num`, `--page-size` | Show 1–100 results per page |
| `--` | Use everything after it as the query. This is useful when a term starts with `-`. |

The dictionary uses `astrodict_ec.txt`, `astrodict_ce.txt`, and `assets/manifest.json`. On first use, the plugin checks the number of bytes and lines, SHA-256, UTF-8, columns, and duplicate entries. It keeps the result in a cache and reads the dictionary again only if the file changes. See the [Dict README (Chinese)](../../plugins/dict/README.md) for its source and terms of use.

### `chime`: CHIME/FRB repeater catalog

Look up repeating fast radio bursts in the CHIME/FRB catalog. XiaoQing can also notify target groups when there's a new repeating source or pulse.

```text
/chime
/chime list
/chime FRB20180916B
/chime help
```

| Command | Result |
|---|---|
| `/chime` | Lists new repeating sources and pulses since the last successful notification |
| `/chime list` | Shows the 5 most recently updated FRBs |
| `/chime FRB20180916B` | Shows an FRB's time, DM, RA, DEC, and SNR. Use its full name. |

Every day at 09:00 and 21:00, the plugin checks the catalog, sends updates to each target group for this task, and records every group's result. If OneBot accepts a notification but doesn't report whether it was delivered, the plugin marks it as complete to avoid sending it twice. That group might not get the update. Messages that clearly fail are sent again at the next check.

Manual lookups reuse catalog data for up to 5 minutes. Scheduled checks always download a fresh copy. The results of the last notification are stored in `data/chime/chime_history.json`. Unsent messages and each target's status are in `data/chime/chime_delivery.json`. See the [CHIME README (Chinese)](../../plugins/chime/README.md) for the catalog source and how interrupted notifications resume.

## 🧩 Execution, operations, and servers

These plugins work with processes on your computer, remote servers, or game servers. What a Bot administrator can do also depends on the permissions of the account running XiaoQing, the remote account, the directories they can access, and the network.

> [!WARNING]
> Everyone in a group can see command output sent there. Use private chat when passwords, file paths, or server details might appear. Run XiaoQing with the fewest permissions she needs, choose which directories she can access, and limit her network access.

### `codex`: Codex CLI background tasks

Bot administrators can give programming tasks to the Codex CLI on this computer, in private chat or in a group. Codex works in the background and returns its results to the same chat. For example:

```text
/codex create my-project cwd:C:/workspace/project
/codex my-project 检查测试失败的原因
/codex status my-project
```

The first command creates a session. The second asks Codex to find out why the tests failed, and the third checks its progress. Each session name, or label, has its own working directory, Codex thread for an ongoing conversation, task queue, and history. Tasks with the same label run one at a time. Tasks with different labels can run together, up to `max_parallel_jobs` (2 by default).

Here are all the commands:

```text
/codex create <name> [cwd:<path>]
/codex <name> <任务>
/codex list
/codex status [name]
/codex cancel <name> [job_id]
/codex clear <name>
/codex delete <name> [--force] [--protected]
```

`clear` removes only queued tasks. `delete` removes a session and moves its history to an archive directory. Add `--force` if a task is still running. To delete a protected session, use both `--force --protected`.

**Configuration**: Use `config.plugins.codex` to set the CLI path, default working directory, allowed root directories, sandbox (file-access limits), approval policy, number of tasks that can run together, queue, time limit, and protected sessions. You can also set up arXiv summary sessions and choose the model for travel postcards (`travel_model`) here.

> [!WARNING]
> Codex uses the same system account as XiaoQing. The `danger-full-access` sandbox setting gives Codex access to all files available to that account. Use it with care.

**Tasks from other plugins**

| Source | Task and result |
|---|---|
| `arxiv_filter` | Daily paper summaries are sent back to the chat. The plugin also offers up to 2000 characters of text to the `xiaoqing_companion` ledger for each group or private chat that received the summary. It uses the tags `arxiv` and `astro-ph`, and offers it only once each day. |
| `xiaoqing_life` | `codex.travel_postcards` sends travel postcard tasks to the fixed `life-travel` session. The finished images go back to XiaoQing Life, which saves them. |
| `xiaoqing_agent` | Each QQ chat uses a separate `agent-<chat>` session. `/xc reset` deletes it along with its conversation history, output files, old archives, and archived long output. No new archive is saved. |

Apart from daily paper summaries, task results are never offered to a ledger.

Data is stored in `data/codex/`, including `sessions.json`, a `conversation.jsonl` for each session, task files, images, output, and archives of deleted sessions. File paths, output, images, queues, processes, and disk use all have separate limits. Unloading or closing the plugin stops all running process trees and saves their state. See the [Codex README (Chinese)](../../plugins/codex/README.md) for exact limits and the rules for arXiv summary tasks.

### `shell`: Local single-command execution

A Bot administrator can run one command on XiaoQing's computer from private chat or a group. For example, if you use Git Bash, `/shell pwd` shows the result code and the current directory. Each command starts a new process. A directory or environment variable changed by one command doesn't carry over to the next.

```text
/shell <命令>
/shell list
/shell help
```

You can use `/sh` or `/exec` instead of `/shell`. `list` shows which commands are allowed and whether they're available in the chosen terminal.

| Configuration | What it does |
|---|---|
| `config.plugins.shell.terminal` | Choose `direct` or `git-bash`. For Git Bash, you must also set its path in `executable`. It starts with `--noprofile --norc -c`. |
| `secrets.plugins.shell.whitelist` | Allowed command names |
| `secrets.plugins.shell.whitelist_mode` | `replace` allows only the commands you list. `extend` adds them to the built-in list. |
| `secrets.plugins.shell.timeout` | Maximum time for each command in seconds. The default is 30. |
| `secrets.plugins.shell.disable_whitelist` | Set this to the JSON boolean `true` to allow any program as the first command |

The plugin checks a command before running it. It rejects chained commands, pipes, command substitution, multiple lines, append redirection, and certain high-risk patterns. Turning on `disable_whitelist` doesn't turn off these checks.

> [!WARNING]
> Programs you allow run with the Bot account's permissions. The allowed list can prevent mistakes, but it doesn't limit what the account can do. For example, if you allow Python, it can still use any files and networks available to the account.

stdout (normal output) and stderr (error output) share a size limit. If there's too much output, QQ shows the beginning and end. If a command times out or is canceled, its entire process tree stops. See the [Shell README (Chinese)](../../plugins/shell/README.md) for path rules and more setup examples.

### `qingssh`: Remote SSH sessions

Bot administrators can connect to saved SSH servers from QQ, then keep entering commands as they would in a terminal. They can see output as it arrives, stop remote commands, and view images. You can also import servers from `~/.ssh/config`. This works in private chats and groups.

```text
/ssh list
/ssh add [名称 主机 [端口] [用户名]]
/ssh remove <服务器名>
/ssh import [Host名|all|全部]
/ssh config
/ssh status
/ssh disconnect [服务器名]
/ssh <服务器名>
```

Add a server with `/ssh add` or `/ssh import`, then connect with `/ssh <服务器名>`. If you add a server in a group, you can use only a key or SSH Agent. You can enter passwords only in private chat.

Once connected, send POSIX Shell commands directly without adding `/ssh`:

| What you send | Result |
|---|---|
| A normal command, such as `pwd` | Runs it on the server and shows the output |
| `cd <path>` | Changes the remote directory used by later commands |
| `停止` | Stops the entire remote process group currently running |
| `showimg <path-or-pattern> [--page N]` | Downloads and shows images from the server |
| `退出` | Ends the session and disconnects |

`showimg` supports `./` and relative or absolute directories. You can use `*`, `?`, and `[]` in the final filename. All matching images are sorted by filename, with 5 per page. Each image comes after its overall number and remote filename. The reply also includes commands for the previous and next pages.

Sessions are kept separate for each user, private chat or group, and server. In a group, only the administrator who started the connection can send commands to that session. Other people's messages aren't affected. A session ends after 10 minutes without activity.

Server details (profiles) are in `data/qingssh/servers.json`. Passwords are kept in Core's secret store, and this file contains only a reference to them. The plugin strictly checks each server's host key against `known_hosts`. Check and add a new host before connecting. It supports one `ProxyJump` and structured `ssh -W` commands. Long output is stored in `data/qingssh/command_outputs/`. See the [QingSSH README (Chinese)](../../plugins/qingssh/README.md) for authentication, output limits, and connection cleanup.

### `jupyter`: Persistent Python kernels

Bot administrators can run Python in private chats or groups. Commands share a kernel, so variables from one command are still available in the next:

```text
/py x = 6
/py print(x * 7)
```

The second command returns `42`. Each user has a separate kernel in every private chat or group. Here are all the commands:

```text
/py print("hello")
/py -t 60 print("bounded")
/py repl
/kernel status|start|restart|shutdown
```

- The default time limit is 30 seconds. Use `-t` to set it from 0.1 to 600 seconds.
- Use `/py repl` to build up code over several messages. Other messages are added to a buffer. Use `run` to run it, `show` to see it, `clear` to clear it, and `help` for help. Send `退出` to leave. It also closes after 10 minutes without activity.
- There are limits on each code request, buffered lines, text output, number of images, and image size and pixels. There's also an overall limit on how many kernels can run.

Kernels start only when needed, and the plugin makes sure they're ready before running code. It automatically removes a kernel, along with its variables, after about 5 minutes without use. When the plugin closes, it stops checking for unused kernels, then closes the active ones. See the [Jupyter README (Chinese)](../../plugins/jupyter/README.md) for optional dependencies and all limits.

### `minecraft`: Minecraft RCON and log forwarding

Connect a private chat or group to a Minecraft Java Edition server. People can talk to players in the game from QQ and see who's online. The plugin uses RCON, a remote management protocol, and the connection belongs only to that private chat or group.

```text
/mc connect <配置名>
/mc status
/mc list
/mc say <消息>
/mc tell <玩家名> <消息>
/mc run <服务器命令>
/mc disconnect
```

| Command | Who can use it |
|---|---|
| `status`, `list`, `say`, `tell` | Everyone in this private chat or group |
| `connect`, `disconnect`, `run` | Bot administrators |

`say` and `tell` send Minecraft `tellraw` text messages with the sender's QQ name. Target selectors and commands in messages are treated as text and don't run.

Set the server address (`host`), `port`, and `log_file` in `config.plugins.minecraft.servers.<profile>`. Put the RCON password for the same profile in `secrets.plugins.minecraft.<profile>`. Each private chat or group has one connection, and its commands run one at a time.

If `log_file` is set, the plugin checks the log every 5 seconds. It sends player messages, joins, leaves, deaths, and advancements to the connected private chat or group. A group must also be in `plugins.minecraft.schedules.check_log.group_ids`, or `default_group_ids` if that's not set. When another group connects, the plugin explains that it can use commands but can't receive log messages.

The plugin saves where it last stopped reading in `data/minecraft/log_cursors/`. It moves forward after a message is sent, or after OneBot accepts it but its final result is unknown, so it doesn't send duplicate messages. If sending clearly fails, it keeps its place and tries again.

> [!WARNING]
> RCON sends passwords and commands without encryption. In real use, limit access to this computer, use an SSH tunnel, or run it on a protected network.

See the [Minecraft README (Chinese)](../../plugins/minecraft/README.md) for setup and forwarding limits.

## 🧩 Content and external services

### `url_parser`: Single-URL previews

If your message contains only one link, XiaoQing can show the page's title, description, and preview image. You don't need a command:

```text
https://example.com/article
```

The link must start with HTTP or HTTPS, with no other text before or after it. Just send it in private chat. In groups, you usually need to mention XiaoQing first. It won't work if the group is muted.

The title comes from `<title>`. The description comes from standard description, Open Graph, or Twitter Card metadata. The image comes from `og:image` or `twitter:image`. If it finds none of these, the plugin doesn't reply.

It opens pages and images without using your login details and can't open addresses on your private network. Each request and redirect checks the URL, DNS, and destination again. Core's message dispatcher calls this plugin directly, so the command list in its `plugin.json` is empty.

| Resource | Limit |
|---|---|
| HTML | 2 MiB |
| Image | 5 MiB, 20 million pixels, and 120 frames |
| Page previews at the same time | 4 |
| Image cache | 128 entries or 128 MiB for up to 7 days, in `data/url_parser/url_previews/` |

See the [URL Parser README (Chinese)](../../plugins/url_parser/README.md) for how it chooses a title, description, and image, and which pages it supports.

### `github`: GitHub Trending

See popular repositories from GitHub's official Trending page for the day, week, or month. `/github` shows the daily list, including each repository's name, language, stars, description, and link:

```text
/github
/github daily
/github weekly
/github monthly
/github help
```

You can also use `/gh` or `/trending`. Each time, the plugin reads up to 50 article entries from the page and shows up to 10 complete repository entries in QQ.

Every day at 08:30, it sends the `daily` list to target groups. It uses `plugins.github.schedules.daily.group_ids`, or `default_group_ids` if that isn't set.

Every day at 09:30, `github_offers` runs in `silent` mode. It finds the first two repositories whose name, description, or language contains a keyword, and adds them to the proactive material ledger:

- The default keywords are `ai`, `llm`, `agent`, and `python`. Change them with `plugins.github.offer_keywords`.
- Each repository is tagged `github` and with the keywords it matches.
- Choose the ledgers with `plugins.github.offer_scopes`. By default, it doesn't offer anything or download the page.

The plugin downloads the page again for every lookup and scheduled task instead of reusing the last result. Manual lookups and the daily update save the latest result in `data/github/trending_<range>_latest.json` and dated copies in `data/github/history/`, keeping 90 for each time range. `github_offers` only chooses repositories and doesn't write these files. If you need an HTTP or HTTPS proxy, set `secrets.plugins.github.proxy`. See the [GitHub README (Chinese)](../../plugins/github/README.md) for details about how it reads the page and uses the proxy.

### `earthquake`: Earthquake alerts

See the latest earthquake report from the China Earthquake Networks Center on Weibo. Manual searches show earthquakes of any magnitude. XiaoQing can also automatically send new reports of magnitude 4.0 or higher to target groups.

```text
/earthquake
/earthquake latest
/earthquake help
```

Every 5 minutes, the plugin first sends any unfinished reports, then checks for new Weibo cards. It sends reports to each target group for this task and saves every group's result. If OneBot accepts an alert but doesn't report its final status, the plugin marks it as complete to avoid sending it twice. That group might not receive it.

`data/earthquake/` stores the last Weibo position it read, a checkpoint for recovery, unsent reports, and cached images. If a state file has an invalid structure, the plugin renames it to `*.corrupt-*` and keeps it, then recovers from a valid checkpoint.

Images come only from Sina's HTTPS image domains. There are size limits for Weibo responses, text, and images.

> [!WARNING]
> These reports are only notifications. Check the China Earthquake Networks Center and your local official sources before making emergency decisions.

See the [Earthquake README (Chinese)](../../plugins/earthquake/README.md) for more about reading positions and network limits.

### `flickr`: Public photography browsing

Browse Flickr's picks of the day, search public photos, and visit Flickr Commons. You can also see a user's public photos or a public album. Send `/flickr` for the first picture of the day, then use `/flickr more` to see more:

```text
/flickr
/flickr search aurora --sort interesting
/flickr search --tags nebula,telescope --license any --date 2026-08
/flickr commons astronomy
/flickr user <用户名或个人页 URL>
/flickr album <相册 URL>
/flickr more [1-5]
/flickr info [照片ID或 URL]
```

| Option | Choices |
|---|---|
| `--sort` | `relevance`, `interesting`, `new`, `old` |
| `--license` | `any`, `cc`, `public-domain`. The default, `any`, includes all public license types. |
| `--date` | Date taken, as `YYYY-MM` or `YYYY-MM-DD` |

Each reply includes the creator, license name and link, and the original Flickr page.

> [!NOTE]
> Being able to see a photo here doesn't mean you can copy or use it freely. Follow the rights listed on its page.

Results are kept separately for each private-chat user or group and user for 15 minutes. `/flickr more` shows 1 more photo by default, or up to 5 at a time.

First, add an API key to `secrets.plugins.flickr.api_key`. Photos are downloaded only from `live.staticflickr.com`. The plugin checks the HTTPS domain, MIME type, file size, pixels, dimensions, and number of frames. It caches up to 256 entries or 256 MiB for 1 hour in `data/flickr/images/`. See the [Flickr README (Chinese)](../../plugins/flickr/README.md) for all commands, how to get a key, licensing, and troubleshooting.

### `twitter`: X/Twitter image cache

The plugin saves images from a chosen account, then sends random ones when people ask. `/twimg` gives you an image that hasn't been sent in the current round:

```text
/twimg
/twitter
/推特
/tw_fetch
/抓取推特
```

The first three commands do the same thing and are available to everyone. Only Bot administrators can use `/tw_fetch` and `/抓取推特`. They find new images in the background, then tell the original chat when they're done. If `/twimg` says there are no saved images, ask an administrator to run a fetch first.

Core also looks for new images in the background at 03:00 every day, in `silent` mode. Manual and scheduled fetches share one task, so they don't download images twice.

When a fetch finds new images, the newest one is added to the proactive material ledgers in `plugins.twitter.offer_scopes`. It's tagged `meme` and `fun`, with an importance of 0.4. Each ledger gets at most one per day. By default, no images are offered.

Set `user_id`, GraphQL headers, cookies, proxy, and `max_pages` in `secrets.plugins.twitter`. The first fetch goes through the timeline until it ends or reaches the page limit. Later fetches stop after two pages in a row have no new images. Up to 4 images download at once.

Images are stored in `data/twitter/images/`, with up to 5000 entries or 2 GiB kept for 90 days. `data/twitter/posted.txt` records confirmed images in the current round. When all images have been sent, a new round starts automatically. See the [Twitter README (Chinese)](../../plugins/twitter/README.md) for login fields, allowed media domains, and resource limits.

### `signin`: Yingshijufeng remote sign-in

Sign in with a shared Youzan/Yingshijufeng account set up by the person running XiaoQing. Only Bot administrators can sign in manually:

```text
/signin yingshi
/签到 yingshi
/signin y
/signin help
```

The first three commands do the same thing. If it works, the reply shows a description, the total number of sign-ins, and any rewards.

The plugin also runs `scheduled_yingshi` at 00:30 every day, using the scheduler's timezone, and sends the result to target groups. Manual and scheduled sign-ins run one after another (`sequential`), so the shared account never sends two requests at the same time.

Set `app_id`, `kdt_id`, `access_token`, and `sid` in `secrets.plugins.signin.yingshijufeng`. The plugin uses only `https://h5.youzan.com`. It first gets a sign-in ID, then signs in. See the [Signin README (Chinese)](../../plugins/signin/README.md) for the configuration structure and response limits.

### `adnmb`: Public A Island browsing and feeds

Browse A Island timelines, boards, threads, and replies in QQ, and manage your anonymous subscriptions. For example, use `/adnmb -f` to see the boards, then `-m` to open one:

```text
/adnmb -t [-p 页码]
/adnmb -f
/adnmb -m <板块名> [-p 页码]
/adnmb -c <串号> [-p 页码]
/adnmb -r <回复号>
/adnmb feed list [-p 页码]
/adnmb feed add <串号>
/adnmb feed del <串号>
```

Use options in any order when browsing. To manage subscriptions, use the `feed` subcommands. You can also write them in Chinese as `订阅 列表|添加|删除`.

Each QQ user's subscriptions are linked to an anonymous UUID made from a seed and their QQ ID. You can choose the seed for your whole installation in `secrets.plugins.adnmb.uuid`. Otherwise, it's the path of the plugin's image cache directory.

> [!WARNING]
> If `uuid` isn't set, moving the data directory changes everyone's subscription identity, so their old subscriptions won't appear. To keep subscriptions long term, set `uuid` first.

Images are stored in `data/adnmb/images/`, with limits on time, number of entries, and total size. Downloaded images are checked for MIME type, dimensions, and pixels. See the [ADNMB README (Chinese)](../../plugins/adnmb/README.md) for network and identity rules.

## 📌 Tools and entertainment

### `choice`: Random selection

Can't decide, or need to draw a winner? Send XiaoQing the choices:

```text
/选择 <问题> <选项1> <选项2> ...
/选择 <问题> <选项...> -n <1-10>
/选择 <问题> <选项...> -n <数量> -u
/选择 "今天吃什么" "ice cream" 火锅
```

For example, `/选择 午饭 火锅 烤肉 日料` randomly chooses hot pot, barbecue, or Japanese food for lunch. It might reply `🎯 午饭：烤肉`, choosing barbecue. Add quotes if a question or choice contains spaces. You can also use `/choice`, `/决定`, or `/抽奖`.

- By default, the same choice can be picked more than once. Adding a choice several times makes it more likely to be picked.
- `-n` picks 1–10 results at once.
- `-u` or `--unique` first removes repeated text, then picks different choices.
- `--` treats everything after it as a choice. Use it if `-n` or `-u` is itself one of your choices.

Give it 2–50 choices, including repeated ones. It uses your system's random source, works only in memory, and doesn't save results. See the [Choice README (Chinese)](../../plugins/choice/README.md) for text-length limits.

### `color`: Traditional and stellar colors

Look up 526 traditional Chinese colors or star colors. You can also add custom colors to a group or private chat, and make a PNG color card.

```text
/color <名称|拼音|HEX|RGB|CMYK> [--picture]
/color list [页码]
/color search <关键词> [--page 页码]
/color random [--picture]
/color star <光谱型>
/color stars [筛选词] [--page 页码]
/color add <名称> <RGB或HEX>
/color delete <名称>
```

For example, `/color 乳白` looks up a milky white color. It shows `#f9f4dc`, along with its RGB, CMYK, and pinyin values. Direct lookups understand names, pinyin without tone marks, HEX, RGB with three numbers, CMYK with four numbers, and main-sequence star types.

If an RGB, HEX, or CMYK color isn't listed, the plugin converts it to D65 CIE L\*a\*b\* and finds the closest match using CIE76. For example, `/color #66CCFF` finds “涧石蓝” and shows how close the match is.

- The catalog and name or pinyin searches show 20 colors per page. The list of star types shows 30. Replies include commands you can copy to change pages.
- The subcommands also have these short options: `-n/-r/-x/-c/-a/-s/-t/-w/-d`.
- You can look up colors in groups or private chats. Only Bot administrators can add or delete custom colors.
- Color names can contain spaces. Groups store colors by group ID, while private chats store them by user. Each group or user can have up to 200 custom colors or 256 KiB.

Traditional colors are in `color.json`, and star colors are in `stellar_colors.txt`. The plugin checks their counts, duplicates, and fields when it loads them. Color cards are cached in `data/color/images/`, with up to 256 entries or 32 MiB kept for 30 days. See the [Color README (Chinese)](../../plugins/color/README.md) for color conversion and data sources.

### `wolframalpha`: Wolfram|Alpha calculations

Ask Wolfram|Alpha questions about math, physics, chemistry, unit conversions, or public data. It replies in the same chat, and anyone can use it:

```text
/alpha 1+1
/wa sin(pi/4)
/alpha --mode=step integrate x^2
/alpha --mode=complete population of China
```

| Mode | What you see |
|---|---|
| `simple` | A short text answer. This is the default. |
| `step` | The steps from an XML result |
| `complete`, or `cp` | The Result pod, or result section, from a JSON response |

You can enter up to 500 characters. First, add your App ID to `secrets.plugins.wolframalpha.appid`.

The plugin uses only the Wolfram|Alpha HTTPS API. It waits up to 30 seconds and handles at most 2 requests at once. Responses can be up to 1 MiB, with up to 20 results. See the [Wolfram|Alpha README (Chinese)](../../plugins/wolframalpha/README.md) for API details and response limits.

### `guess_number`: Number-guessing sessions

Play a number-guessing game in a group or private chat. Choose a difficulty, then send a number:

```text
/猜数字 [简单|普通|困难|地狱]
/猜数字 status
/猜数字 restart
```

After each guess, XiaoQing tells you whether it's too high or too low, how many tries you have left, and the new range. Use standard ASCII digits. Send `状态` to see your progress or `退出` to stop. `/猜数字 restart` starts a new game at normal difficulty. The game ends automatically after 3 minutes without a message.

| Difficulty token | Range | Attempts |
|---|---:|---:|
| 简单 (easy) | 1–50 | 10 |
| 普通 (normal) | 1–100 | 7 |
| 困难 (hard) | 1–200 | 8 |
| 地狱 (extreme) | 1–1000 | 10 |

Core stores the target number, current range, attempts, history, and difficulty in a session. An incorrectly formatted guess doesn't use a try. Each person can have one game at a time in each private chat or group. See the [Guess Number README (Chinese)](../../plugins/guess_number/README.md) for session and input rules.

### `qingpet`: QQ group pets

Adopt a pet in your group, then feed it, keep it clean, and play with it every day. You can also train it, send it exploring, dress it up, and interact with other members. Every QQ group's pets, users, items, economy, social activity, events, and trades are separate. Group administrators can change its settings, create events, and manage members who use the game.

Try these in a group first:

```text
/宠物 领养 小白
/宠物 状态
/宠物 喂食 apple
/宠物 清洁
```

They adopt a pet named 小白, show its status, feed it an apple, and clean it. Your pet starts as an egg. Its status includes five attributes, its stage, experience, items and money, outfit, and titles. Taking care of it changes its attributes, experience, and task progress. If you repeat an action too soon, it tells you how long to wait.

**Help and basic care**

```text
/宠物 帮助 <基础|进阶|道具|社交|玩法|管理>
/宠物 领养 <名字>
/宠物 状态 [群号]
/宠物 喂食|清洁|玩耍|睡觉|起床 [群号]
/宠物 训练 [群号] [体力|敏捷|智力]
/宠物 探索 [群号] [森林|海边|山洞|废墟]
/宠物 治疗 [群号] [药品]
/宠物 rename [群号] <新名字>
/宠物 召回 [群号]
```

If you have one pet, commands in private chat find its group automatically. If you have pets in several groups, put the group ID after the subcommand and before any other arguments. For example, use `/宠物 任务 领取 <群号>`.

**Items, social actions, and games**

```text
/宠物 商店|背包|购买|使用 ...
/宠物 装扮 <商店|查看|购买|穿戴|卸下> ...
/宠物 查看|互访|摸摸|送礼|留言 @QQ号 ...
/宠物 排行 [care_score|intimacy|experience|coins]
/宠物 游戏 <猜拳|骰子|赛跑> ...
/宠物 任务 [领取] [群号]
/宠物 群任务 [领取]
/宠物 title
/宠物 活动 [领取 <活动ID>]
/宠物 展示 [投票 @QQ号]
```

**Trading and management**

```text
/宠物 交易 <列表|挂单|购买|撤单> ...
/宠物 管理 <开启|关闭>
/宠物 管理 配置 <查看|设置> ...
/宠物 管理 <重置|删除|封禁|解封> @QQ号 ...
/宠物 管理 日志|统计
/宠物 管理 活动 创建 ...
/宠物 管理 公告 <展示会|结束展示会> ...
```

Trading is off by default. To turn it on, a group administrator can send `/宠物 管理 配置 设置 trade_enabled true`. Only group administrators can use `管理` commands, and only in a group.

> [!WARNING]
> `重置` (reset) resets a member's pet, while `删除` (delete) permanently deletes it. Neither can be undone automatically. Add `确认` (confirm) at the end to continue. Otherwise, the command only shows a warning.

Trades, treatment, rewards, tasks, events, and shows can't accidentally apply the same action twice. When they change coins or other assets, charges and rewards either all succeed or nothing changes. Coins and friendship points are stored in `users`, and every change is recorded in `asset_ledger`.

Core sends messages about falling pet stats, show results, and weekly activities to the right group in `targeted` mode. Daily resets and expired trade listings are handled in `silent` mode. All data is in `data/qingpet/qingpet/qingpet.db`. See the [QingPet README (Chinese)](../../plugins/qingpet/README.md) for growth requirements and group settings, and the [quick start (Chinese)](../../plugins/qingpet/QUICKSTART.md) for setup checks.

### `echo`: Echo and greeting example

To make sure XiaoQing receives messages and can reply, send `/echo 你好`. She replies `你好`, which means “hello”:

```text
/echo <文本>
/回显 <文本>
/hello
/你好
```

`/echo` and `/回显` keep line breaks and tabs. Text can be up to Core's limit for one QQ text message, currently 3000 characters. Other control characters cause an error. `/hello` and `/你好` don't take any arguments. They check your QQ ID, then greet you.

The plugin provides only `handle()` and has no configuration, credentials, network requests, data files, or scheduled tasks. Use the [Echo README (Chinese)](../../plugins/echo/README.md) as a starting point for a simple plugin.

### `example_source`: Example source following the integration convention

This example lets you use private chat to ask XiaoQing to pass on a message. It follows the three steps in [Connecting a new source](03-plugin-development.md#connecting-a-new-source). It comes with the repository but isn't loaded by default (`enabled` is `false` in `plugin.json`).

```text
/relay send <QQ号> <内容>
/relay list
/带话 ...
```

- `send` saves your message, then offers it to the recipient's proactive material ledger. XiaoQing can bring it up in their private chat. If the ledger is off, the message is only saved. This command's `effect` is `send`, so an unattended scheduled task needs its owner's approval first.
- `list` lets the recipient read their messages. Its `effect` is `read`, so it can run without approval.

Resetting the recipient's private chat also deletes messages left for them. Data is stored in `data/example_source/notes/u<QQ>.json`. See the [Example Source README (Chinese)](../../plugins/example_source/README.md) for how to turn it on.

## ⌨️ Command entry index

This table comes from each plugin's `plugin.json` file. It lists every top-level command with its aliases, permissions, and where it works. To see subcommands, arguments, and examples, send `/help <command>`.

Permissions here apply to top-level commands. Their subcommands might need more access, as explained in each plugin's entry. “Group administrator” includes the current group's owner, its administrators, and Bot administrators.

| Plugin | Commands and aliases | Permission | Scene |
|---|---|---|---|
| `adnmb` | `/adnmb`, `/a岛`, `/岛` | Public | Private, Group |
| `ads_paper` | `/paper` | Public | Private, Group |
| `apod` | `/apod`, `/每日一天文图` | Public | Private, Group |
| `arxiv_filter` | `/arxiv`, `/论文` | Public | Private, Group |
| `astro_tools` | `/astro` | Public | Private, Group |
| `bot_core` | `/help`, `/h`, `/帮助`, `/commands`, `/命令目录`, `/catalog` | Public | Private, Group |
| `bot_core` | `/reload`, `/重载` | Bot administrator | Private, Group |
| `bot_core` | `/plugins`, `/插件` | Public | Private, Group |
| `bot_core` | `/闭嘴`, `/shutup`, `/mute`, `/安静` | Bot administrator | Group |
| `bot_core` | `/说话`, `/speak`, `/unmute` | Bot administrator | Group |
| `bot_core` | `/set_secret`, `/setsecret`, `/设置密钥` | Bot administrator | Private |
| `bot_core` | `/get_secret`, `/getsecret`, `/查看密钥` | Bot administrator | Private |
| `bot_core` | `/metrics`, `/stats`, `/性能`, `/指标` | Bot administrator | Private, Group |
| `chat` | `/chat`, `/gpt`, `/ai` | Public | Private, Group |
| `chime` | `/chime`, `/frb` | Public | Private, Group |
| `choice` | `/choice`, `/决定`, `/选择`, `/抽奖` | Public | Private, Group |
| `codex` | `/codex` | Bot administrator | Private, Group |
| `color` | `/color`, `/颜色`, `/色彩` | Public | Private, Group |
| `dict` | `/dict`, `/词典`, `/字典` | Public | Private, Group |
| `earthquake` | `/earthquake`, `/地震` | Public | Private, Group |
| `echo` | `/echo`, `/回显` | Public | Private, Group |
| `echo` | `/hello`, `/你好` | Public | Private, Group |
| `example_source` | `/relay`, `/带话` | Public (not loaded by default) | Private |
| `flickr` | `/flickr`, `/flicker`, `/弗里克` | Public | Private, Group |
| `github` | `/github`, `/gh`, `/trending` | Public | Private, Group |
| `guess_number` | `/猜数字`, `/guess`, `/猜` | Public | Private, Group |
| `jupyter` | `/jupyter`, `/py`, `/python` | Bot administrator | Private, Group |
| `jupyter` | `/kernel`, `/内核` | Bot administrator | Private, Group |
| `minecraft` | `/mc`, `/minecraft` | Public (`connect`, `disconnect`, `run` are for Bot administrators) | Private, Group |
| `minecraft` | `/mcconnect`, `/mc连接` | Bot administrator | Private, Group |
| `minecraft` | `/mcdisconnect`, `/mc断开` | Bot administrator | Private, Group |
| `pendo` | `/pendo` | Public | Private |
| `pendo` | `/日程` | Public | Private |
| `pendo` | `/待办` | Public | Private |
| `pendo` | `/日记` | Public | Private |
| `qingpet` | `/qingpet`, `/宠物`, `/pet` | Public | Private, Group |
| `qingssh` | `/ssh`, `/SSH`, `/远程`, `/ssh连接`, `/sshconnect` | Bot administrator | Private, Group |
| `qingssh` | `/ssh断开`, `/sshdisconnect`, `/ssh退出` | Bot administrator | Private, Group |
| `qingssh` | `/ssh列表`, `/sshlist`, `/ssh服务器` | Bot administrator | Private, Group |
| `qingssh` | `/ssh添加`, `/sshadd` | Bot administrator | Private, Group |
| `qingssh` | `/ssh删除`, `/sshremove`, `/sshdel` | Bot administrator | Private, Group |
| `qingssh` | `/ssh导入`, `/sshimport` | Bot administrator | Private, Group |
| `qingssh` | `/sshconfig`, `/ssh配置` | Bot administrator | Private, Group |
| `qingssh` | `/ssh状态`, `/sshstatus`, `/ssh连接数`, `/sshactive` | Bot administrator | Private, Group |
| `shell` | `/shell`, `/sh`, `/exec` | Bot administrator | Private, Group |
| `signin` | `/signin`, `/签到` | Bot administrator | Private, Group |
| `smalltalk` | `/记忆`, `/记住`, `/学习` | Bot administrator | Private, Group |
| `smalltalk` | `/对话` | Bot administrator | Private, Group |
| `smalltalk` | `/删除对话` | Bot administrator | Private, Group |
| `twitter` | `/twimg`, `/twitter`, `/推特` | Public | Private, Group |
| `twitter` | `/tw_fetch`, `/抓取推特` | Bot administrator | Private, Group |
| `url_parser` | Automatic single-URL trigger | Public | Private, Group |
| `voice` | `/语音`, `/念`, `/tts` | Public | Private, Group |
| `wolframalpha` | `/alpha`, `/wolfram`, `/wa`, `/计算` | Public | Private, Group |
| `xiaoai` | `/米家`, `/小爱`, `/xiaoai` | Bot administrator | Private |
| `xiaoqing_agent` | `/agent` | Public (tools follow initiator permissions) | Private, Group |
| `xiaoqing_chat` | `/xc` | Public | Private, Group |
| `xiaoqing_chat` | `/qq` | Bot administrator | Private |
| `xiaoqing_companion` | `/companion`, `/主动` | Public (switching a group's ledger needs a group administrator) | Private, Group |
| `xiaoqing_life` | `/life` | Bot administrator | Private, Group |
| `xiaoqing_memory` | `/mem` | Bot administrator | Private |

## ⏰ Scheduled-task index

Times usually use `config.timezone`, which defaults to `Asia/Shanghai`. Tasks can set their own timezone. For example, `xiaoqing_life` travel postcards use Beijing time.

“Delivery” tells you where results go:

| Delivery mode | Where the result goes |
|---|---|
| `broadcast` | Sends the same result to all the task's target groups |
| `targeted` | The plugin chooses a group or private chat for each message. Groups must be among the task's target groups. |
| `reply` | The plugin sends each message to the chat where the request was made |
| `silent` | Runs the task without sending messages |

Both `broadcast` and `targeted` use the same target-group settings. Core uses the first one set in this order:

1. `plugins.<plugin>.schedules.<task ID>.group_ids` in your deployment configuration. An empty list means this task doesn't send messages to any group.
2. `group_ids` in the task entry.
3. The shared `default_group_ids`.

For example, add this to `config/config.json` to send APOD to only one group:

```json
{
  "plugins": {
    "apod": {
      "schedules": {
        "apod_daily": {
          "group_ids": [123456789]
        }
      }
    }
  }
}
```

Use the task ID from the table below in your configuration. See [Schedule fields](03-plugin-development.md#schedule-fields) for all delivery rules.

| Plugin | Task ID | Handler | Time | Delivery | Function |
|---|---|---|---|---|---|
| `ads_paper` | `ads_paper_offers` | `scheduled_offers` | Daily 09:00 | `silent` | Offer upcoming deadlines, new citations, and papers matching each person's research interests to their own ledger |
| `apod` | `apod_daily` | `scheduled` | Daily 13:30 | `broadcast` | Send the daily astronomy picture |
| `arxiv_filter` | `check_10_00`, `check_10_30`, `check_11_00`, `check_11_30`, `check_afternoon` | `scheduled_check` | Weekdays 10:00–19:30, every half hour | `broadcast` | Check that day's list and send recommendations. The first four tasks each run once, while `check_afternoon` runs every half hour from 12:00. |
| `arxiv_filter` | `final_check_12_00` | `scheduled_final_check` | Weekdays 20:00 | `broadcast` | Make the last check of the day |
| `chime` | `chime_check` | `scheduled_check` | Daily 09:00, 21:00 | `targeted` | Check for updates to the repeating-source catalog |
| `earthquake` | `poll` | `scheduled` | Every 5 minutes | `targeted` | Send new earthquake reports of magnitude 4.0 or higher |
| `github` | `daily` | `scheduled` | Daily 08:30 | `broadcast` | Send the daily Trending list |
| `github` | `github_offers` | `scheduled_offers` | Daily 09:30 | `silent` | Offer popular daily Trending repositories that match keywords to proactive material ledgers. It downloads the page only if `offer_scopes` is set. |
| `minecraft` | `check_log` | `scheduled` | Every 5 seconds | `targeted` | Forward server log events |
| `pendo` | `pendo_reminders` | `scheduled` | Every minute | `targeted` | Send event and task reminders |
| `pendo` | `pendo_daily_briefing` | `scheduled_daily_briefing` | Every minute | `targeted` | Send daily briefings at each user's local time |
| `pendo` | `pendo_diary_reminder` | `scheduled_diary_reminder` | Every minute | `targeted` | Send journal reminders at each user's local time |
| `pendo` | `pendo_migrate_todos` | `scheduled_migrate_todos` | Minute 05 every hour | `targeted` | After a user's local date changes, move unfinished planned tasks from yesterday forward, once per user each day |
| `pendo` | `pendo_prune_operation_logs` | `scheduled_prune_operation_logs` | Daily 00:15 | `silent` | Remove expired operation logs and undo snapshots |
| `pendo` | `pendo_weekly_finance_summary` | `scheduled_weekly_finance_summary` | Every minute | `targeted` | Send weekly financial summaries at 21:00 on Sunday, in each user's timezone |
| `pendo` | `pendo_month_end_finance_summary` | `scheduled_month_end_finance_summary` | Every minute | `targeted` | Send monthly financial summaries at 21:00 on the last day of the month, in each user's timezone |
| `pendo` | `pendo_cleanup_demo_data` | `scheduled_cleanup_demo_data` | Minute 15 every 6 hours | `silent` | Remove expired data from the web demo |
| `qingpet` | `qingpet_decay` | `scheduled_decay` | Every minute | `targeted` | Reduce pet stats over time |
| `qingpet` | `qingpet_daily_reset` | `scheduled_daily_reset` | Daily 00:00 | `silent` | Reset daily pet activity |
| `qingpet` | `qingpet_trade_expiry` | `scheduled_trade_expiry` | Every 5 minutes | `silent` | Handle expired trade listings |
| `qingpet` | `qingpet_pet_show_settlement` | `scheduled_pet_show_settlement` | Every minute | `targeted` | Finish pet shows that have ended |
| `qingpet` | `qingpet_weekly_activity` | `scheduled_weekly_activity` | Monday 10:00 | `targeted` | Calculate weekly activity results |
| `qingssh` | `cleanup` | `cleanup_orphans` | Every minute | `silent` | Disconnect SSH connections that have no active session |
| `signin` | `yingshi` | `scheduled_yingshi` | Daily 00:30 | `broadcast` | Sign in to Yingshijufeng each day |
| `twitter` | `twitter_fetch` | `scheduled_fetch` | Daily 03:00 | `silent` | Find new images in the background |
| `xiaoai` | `xiaoai_auth_health` | `scheduled_auth` | Every 30 minutes | `targeted` | Check and automatically renew Xiaomi Home and XiaoAi authorization. Send a private message if the user needs to log in again. |
| `xiaoqing_chat` | `xiaoqing_chat.daily_life` | `scheduled_daily_life` | Daily 05:30 | `silent` | Plan small events for XiaoQing's day based on her persona and routine |
| `xiaoqing_chat` | `xiaoqing_chat.life_memes` | `scheduled_life_memes` | Minutes 07 and 37 every hour | `silent` | Import memes from `xiaoqing_life` into the media library, when allowed by `life.enable_life_memes` |
| `xiaoqing_chat` | `xiaoqing_chat.memory_sync` | `scheduled_memory_sync` | Minutes 13 and 43 every hour | `silent` | Send queued chat messages and memory updates. If the service is unavailable, continue when it returns. |
| `xiaoqing_chat` | `xiaoqing_chat.proactive` | `scheduled_proactive` | Every 20 minutes | `targeted` | Start conversations in quiet groups as another member, and privately contact people whose ledger is on. `proactive.enabled` controls it, and the included behavior configuration turns it on. |
| `xiaoqing_chat` | `xiaoqing_chat.urgent_proactive` | `scheduled_urgent_proactive` | Every minute | `targeted` | Check a chat right away when its ledger receives highly important or soon-due material, using the usual proactive message rules. If there's nothing new, do nothing. It uses its own task ID for target groups. If you set groups for `xiaoqing_chat.proactive`, set the same groups here too. |
| `xiaoqing_chat` | `xiaoqing_chat.life_followups` | `scheduled_life_followups` | Every 5 minutes | `reply` | When XiaoQing is awake and has finished a friend's video, return to that chat with a sentence or two. This is controlled by `life.enable_watch_requests`. |
| `xiaoqing_life` | `xiaoqing_life.tick` | `scheduled_tick` | Every 15 minutes | `silent` | Use her routine, limits, and interests to decide whether to browse, then browse in the background if needed. After checking, add new experiences to shared memory. This requires `enabled`, which is off by default. |
| `xiaoqing_life` | `xiaoqing_life.travel` | `scheduled_travel` | Hourly, Beijing time | `silent` | If there are no travel postcards for the day, ask Codex to draw them in the background, then save them. Both `enabled` and `travel_enabled` must be on. |
| `xiaoqing_memory` | `xiaoqing_memory.tick` | `scheduled_tick` | Every 30 minutes | `silent` | Save how often memories have been used. Organize scopes with new events in the background at night or when enough events have built up. Once each night, also update the page about XiaoQing, check its content, and clean up all scopes. Nothing is organized when `enabled` is off. |

Pendo checks for briefings, journal reminders, and financial summaries every minute, but sends them based on each user's timezone.

## 💾 Plugin data and backups

By default, plugins store their runtime data here:

```text
data/<plugin_name>/
```

Back up each kind of data as follows:

| Type | Examples | What to back up |
|---|---|---|
| SQLite | Pendo, QingPet | Keep the main database, WAL (recent writes), and SHM (shared state) files in sync. Check the database after backing it up. |
| Atomic JSON, written in full before it replaces the old file | Chat, Smalltalk, CHIME, Earthquake | Keep the main files, backups, and quarantined copies. Ordinary JSON files often have `.bak` copies, while Earthquake uses a checkpoint. Damaged files might have `*.corrupt-*` in their name. |
| Media cache | APOD, Twitter, URL Parser, Color, Voice | Use the size limit and lifetime (TTL) to decide whether you need a backup. After restoring it, make sure each file still matches its content. Missing files must also be available to download or create again. |
| Sessions and artifacts | Codex, QingSSH | Back up indexes, conversations, archives, and task output together |
| Model assets | arXiv Filter | Back up the configuration, weights, tokenizer, and SHA-256 values |

Source code, public configuration, secrets, business data, and logs should be released or backed up separately. Syncing the source code doesn't back up your data.

> [!WARNING]
> Don't copy just an active `.db` file while XiaoQing is running. It might miss the latest data in the WAL file. Use SQLite's backup API to create a consistent copy.

## ✅ Plugin verification

After changing or deploying a plugin, use UAT (user acceptance testing) to check that its commands match its `plugin.json`.

The first command shows the plan without running any tests. The second checks one plugin's commands through WebSocket. Replace `<plugin_name>` with the plugin's name:

```bash
python scripts/run_full_uat.py --plan-only
python scripts/run_full_uat.py --phases ws-matrix --matrix-plugins <plugin_name>
```

| What to test | Options to add |
|---|---|
| External services | `--include-external --scenario-fixtures <file>` |
| Chat quality | `--include-chat-quality`. This calls real models and might cost money. |

After the tests, the UAT report shows which commands were checked, valid and invalid inputs, permissions, state changes, and cleanup results.

Related documents:

- [Plugin development](03-plugin-development.md)
- [Configuration](06-configuration.md)
- [Message flow](08-message-flow.md)
