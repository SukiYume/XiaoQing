# 09 - Plugin manual

[中文](../09-plugins.md) | English

Find the plugin for what you want XiaoQing to do. Each entry says what the plugin can do for you, gives a few common commands, and explains who can use it and what limits it has. Every entry ends with a link to the plugin's own README, which is in Chinese and lists all of its commands, settings, and data files.

Your instance may load only some of these plugins. In any chat, send `/plugins` to see which ones are loaded, or `/help <command>` to see the syntax and aliases your version accepts. The examples use the real commands, so some contain Chinese words.

> [!TIP]
> See [Getting started](01-getting-started.md) for deployment and the [activation matrix](06-configuration.md#activation-matrix) for settings changes.

---

## Use the help catalog

If you forget a command, you can look it up step by step in any chat:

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
| Models used by each task | `config.ai.routes`, keyed by `<route>` for a route shared by all plugins or `<plugin_name>.<route>` for a plugin-specific one. See [plugin route](06-configuration.md#plugin-route) |

The `config.` and `secrets.` prefixes point to `config/config.json` and `config/secrets.json`. For example, `secrets.plugins.chat.token` means the `token` field inside `chat`, under `plugins`, in `config/secrets.json`. A `plugins.<plugin_name>` path without either prefix is in `config/config.json`.

There are three permission levels. Each level can also use commands from the levels above it:

| Permission | Who can use the command |
|---|---|
| Public or everyone | Anyone who can chat with XiaoQing |
| Group administrator | The current group's owner and administrators |
| Bot administrator | The accounts listed in `admin_user_ids` at the top level of `config/secrets.json` or in a channel's settings, and any accounts joined to them with `/link`. See [Bot Core (Chinese)](../../plugins/bot_core/README.md#使用条件) |

---

## Core and personal management

### `xiaoai`: Xiaomi Home and XiaoAi bridge

Ask about or control your Xiaomi Home devices with a message in private chat. Only Bot administrators can use this plugin:

```text
/米家 查询 家里温湿度多少
/米家 关灯泡，开台灯
```

The first example checks the home temperature and humidity, and the second turns off a bulb and turns on a desk lamp. `查询` (query) marks a request that only reads.

Before first use, install the `xiaoai` extra, log in by scanning a QR code in private chat, and choose a speaker. The steps are in the Xiaomi Home [requirements (Chinese)](../../plugins/xiaoai/README.md#使用条件) and [QR login (Chinese)](../../plugins/xiaoai/README.md#扫码登录). Natural-language control also needs a model for `xiaoai.plan` in `ai.routes`. The `设备` (devices) and `能力` (capabilities) commands and structured calls don't need a model.

**Common commands**

| Command | Result |
|---|---|
| `/米家 <your words>` | Looks up or controls devices as you ask |
| `/米家 查询 <your words>` | Only reads device status or the weather, with a forecast of 1 to 7 days. If the request would change a device, none of it runs |
| `/米家 设备` | Lists device names and online status. Devices with the same name also show an ID. |
| `/米家 能力 <ID>` | Lists what you can check, change, and run on a device. You can also use the device name. |
| `/米家 天气城市 北京` | Saves Beijing as your default city, so you don't need to name a city when you ask about the weather |
| `/米家 份量 <ID> 10` | Saves an estimated portion size of 10 grams for a feeder |

The plugin finds the properties, actions, and events each device exposes through MIoT, Xiaomi's device specification. Structured calls give you exact control. The XiaoQing agent also uses these commands to check and control devices for you. For a lookup she uses `/米家 查询`, which also runs directly when one of her scheduled tasks is due and nobody is present. To change a device she uses `/米家 <your words>`, which waits for your approval when nobody is present.

**Supported devices and limits**

- Temperature and humidity come directly from your sensors. Weather comes from Open-Meteo.
- You can only turn infrared bulbs on or off. Infrared air conditioners also support mode, temperature, fan, and swing. Selected controls, including exact fan levels and swing, are sent silently through your XiaoAi speaker. The reply marks them as unconfirmed. Infrared devices don't report their status, so check the device itself.
- Every 30 minutes, the plugin checks authorization and renews it automatically. If you need to log in again, XiaoQing privately reminds the linked user.

> [!WARNING]
> Device actions affect real lights, air conditioners and feeders. If a request has several steps and fails partway, the steps already done aren't undone, so when you see "unconfirmed" check the device before you retry. The login token is stored in plain text in `data/xiaoai/token.json`. Natural-language parsing sends your request and device information (name, room, model, online status) to the model you configured.

See the [plugin guide (Chinese)](../../plugins/xiaoai/README.md) for safety checks, feeder rules, and troubleshooting.

### `bot_core`: Core management

Everyone can use it to browse the command catalog and the loaded plugins, and to link several accounts of the same person in private chat. Bot administrators can also mute groups, manage secrets, and view runtime metrics.

| Command | Where and who | What it does |
|---|---|---|
| `/help [query] [page N]` | Public | Browse or search the command catalog. `/help json` exports a structured catalog |
| `/plugins` | Public | Show the loaded plugins |
| `/link` | Public, private chat | On the primary account, issues a code valid for 10 minutes. On a secondary account, `/link <code>` completes the [link](06-configuration.md#link-accounts). Linked accounts share all permissions of the primary account |
| `/link primary [account]` | Public, private chat | Sent from a secondary account, it makes that account the primary. Sent from the primary account, name the secondary account to switch to. Personal scheduled tasks, reminders, and proactive messages then go to the new primary account |
| `/unlink [account]` | Public, private chat | Removes the link of the current account. On the primary account, name the secondary account to detach. Merged data stays with the primary account |
| `/闭嘴 [duration]`, `/说话` | Bot administrator, group | Pause or resume ordinary replies in this group |
| `/set_secret <path> <value>` | Bot administrator, private chat | Update an existing path in `secrets.json` |
| `/get_secret <path>` | Bot administrator, private chat | Show a masked value, or the key names when the path points to an object |

Bot administrators also have commands for runtime metrics and the restart reminder. See the README.

- If any linked account is listed in `admin_user_ids`, the person is a Bot administrator on every linked account. `/link` and `/unlink` must be sent by the person themselves; an agent cannot run them for you.
- `/闭嘴` lasts 10 minutes when you give no duration. You can also write `30` (minutes), `1.5h`, `2小时`, or `30分钟`, up to 24 hours. While muted, ordinary chat and link previews stop in that group, while commands, active sessions, and the short reply to XiaoQing's bare name keep working. The mute is kept only in memory and ends on restart.
- `/set_secret` can change only a path that already exists, then publishes a new version of the settings. `/get_secret` never shows the full value.
- With `xiaoqing_agent` enabled, a Bot administrator can also just tell XiaoQing in a private chat “把签到的 token 改成……”, and she runs `/set_secret` for you. Afterwards she replaces the value with `〔已隐去〕` in her own task records, the chat history, and memory, while the config path stays as it is. If any of these could not be hidden, her reply tells you which one. When a scheduled task is due and nobody is present, she does not run this command.

> [!WARNING]
> Values you send with `/set_secret` stay in your chat history with XiaoQing. Replace the credential if that history might have been exposed. Linked accounts share all permissions of the primary account, including administrator commands, so if an account is lost, run `/unlink <account>` on the primary account immediately.

Aliases, the replies to each command, and the accepted secret paths and values are in the [Bot Core README (Chinese)](../../plugins/bot_core/README.md).

### `pendo`: Personal time and information management

Keep track of events, tasks, notes, journals, income, and expenses in chat. Pendo reminds you when something is due, and you can search, import, and export your data. Use the web console when you want to organize everything, a Scriptable widget for a quick look on your iPhone, or subscribe to your events in the system calendar. Everyone can use Pendo, but its commands work only in private chat. Each user's data is kept separate.

Send `/pendo` to see the modules, and `/pendo help event` to see the commands of the event module. Other modules work the same way. `/日程`, `/待办`, and `/日记` are shortcuts for `/pendo event`, `/pendo todo`, and `/pendo diary`, with the same subcommands and arguments. For example, `/待办 list today` is the same as `/pendo todo list today`. Try these:

```text
/pendo event add 明天9点组会，提前30分钟提醒
/pendo todo add 写周报 plan:2030-05-01 cat:工作 p:2
/pendo note add title:会议纪要 content 讨论部署方案 cat:工作 #复盘
/pendo diary add 今天完成了项目复盘 mood:happy score:8
/pendo ledger quick 35.5 午饭 cat:餐饮
/pendo search 组会 type=event range=last30d
/pendo web token
/pendo undo
```

When a command succeeds, XiaoQing shows what she saved and its 8-character ID. Use this ID to view, edit, or delete the item.

- Events are single, recurring, or multi-node. A recurring event creates at most 365 occurrences at a time. If a new event overlaps another one, Pendo explains the conflict first and creates it only after you reply `yes`.
- Reminders go to the private chat of your primary account. If you don't confirm one, Pendo sends it again every 5 minutes, up to 3 more times. Quiet hours are 23:00 to 07:00 by default. Ordinary reminders wait until they end, and reminders for important items still arrive. Use `/pendo confirm <id>` to confirm a reminder.
- You can undo a deletion or edit with `/pendo undo` for 5 minutes. Deleting an event collection, or all tasks or notes in a category, has no confirmation step, so check what you are deleting first.
- Journal text is not sent to external AI by default. Send `/pendo settings ai_consent on` to allow it. This setting covers only journals. Natural-language parsing of events and similar text may use the external AI you have configured.
- The ledger stores amounts in integer cents and displays totals in yuan (¥). When you leave out `cat:`, Pendo reuses the category you used most in entries with the same direction, income or expense, and exactly the same summary. If there is no such entry, it uses the suggested category in `guess:`, and without `guess:` it files the entry under “其他” (other).
- When several accounts are linked, they share one set of data, which belongs to the primary account.
- Due events, tasks, and the daily briefing are also offered to XiaoQing, who may bring them up in private chat. Without `xiaoqing_companion`, reminders and briefings are still sent directly.
- In the web console, a one-time login code is valid for 7 days and works once, and the browser session lasts 7 days after login. Don't share your login code, Widget Token, or calendar subscription link. Anyone who has one can read your events. If a token leaks, send `/pendo web widget-revoke` to revoke it.
- Markdown exports from chat are for reading and can't be imported again. To back up or move your data, use the `.pendo.zip` bundle on the web console's data transfer page. You preview it before importing, and records with an existing ID or the same source are not overwritten.
- To set up the iPhone widget and calendar subscription, see the [Scriptable guide](pendo-scriptable-widget.md).

For all commands, personal settings, data files, and troubleshooting, see the [Pendo README (Chinese)](../../plugins/pendo/README.md).

### `wechat_secretary`: Personal WeChat secretary

Sorts the owner's own WeChat messages. XiaoQing records items in Pendo when it is clear who should do them and when, then sends a summary and a draft reply to the owner in a private QQ chat. The owner sends the reply in WeChat. Only the owner can use this plugin, and it is off by default.

The WeChat databases are on a Windows computer, so that computer runs a separate read-only node that sends messages to XiaoQing over SSH. The [README (Chinese)](../../plugins/wechat_secretary/README.md#远端小青) explains how to configure both sides.

| Command | Result |
|---|---|
| `/wx recent [chat]` | Lists recently active chats, or shows the latest messages of one chat |
| `/wx search <keyword> [@chat]` | Searches message text |
| `/wx drafts` | Lists unfinished drafts and their IDs |
| `/wx chats`, `/wx tier <chat> <all\|mention\|mute>` | Shows and sets which chats are checked for work |
| `/wx status` | Shows whether the computer is connected, how far the sync has got, and how many drafts are waiting |
| `/wx run <ID>` | Approves the change described in a draft. Codex on the computer carries it out |
| `/wx drop <ID>` | Ignores a draft |
| `/wx help` | Shows all commands and explains the `all`, `mention` and `mute` settings |

- Read-only tasks, such as looking something up or writing a draft, go to Codex on the computer automatically. Tasks that change files wait for the owner's approval. Each task runs once. After a timeout or a lost connection, the owner is asked to check the result, and the task is not repeated.
- By default, every private message is checked. In groups, only messages that mention the owner or everyone, or that quote the owner, are checked. Official and system accounts are only archived. Messages sent in quick succession share one card.
- A draft is cancelled when the owner replies in that private chat, or quotes the message in the group. When a sender recalls a message, the owner is asked to review anything already recorded in Pendo.

> [!WARNING]
> Both sides store the messages as plain text. The Codex read-only sandbox does not limit what Codex can read, so choose the directories it may work in as described in the [README (Chinese)](../../plugins/wechat_secretary/README.md#本机文件任务的边界).

---

## Intelligent chat and voice

Five plugins work together to create XiaoQing. You can simply chat with her while the other four plugins supply material, remember things, or help her complete tasks:

| Plugin | What it does |
|---|---|
| `xiaoqing_chat` | Chats with people and decides when and how to speak |
| `xiaoqing_agent` | Carries out tasks people ask XiaoQing to do |
| `xiaoqing_life` | Browses the web in her free time and remembers what she finds |
| `xiaoqing_memory` | Remembers people, groups, and XiaoQing's own experiences |
| `xiaoqing_companion` | Keeps the things other plugins offer for each person or group, so chat can choose what to bring up on its own |

The entries below explain how to turn on and use each plugin, along with its limits. [The XiaoQing runtime](02-architecture.md#the-xiaoqing-runtime) explains how they share work, services, and data. To see who can use each service and capability (access Core grants to a plugin), read [Declared services and capabilities](03-plugin-development.md#declared-services-and-capabilities).

### `xiaoqing_chat`: Persona chat runtime

XiaoQing Chat lets XiaoQing join group and private chats like any other member. She decides when to join in and whom to answer. She understands images and memes, remembers what people say, and picks up a group's expressions and slang. Each possible reply must pass local checks before she sends it. The chat model can correct a draft once using the reason supplied by the local checks. Set the character's name with `bot_name`.

`smalltalk_provider` tells Core which plugin should handle ordinary chat. Set it to `xiaoqing_chat` to use this plugin. You can also talk to XiaoQing directly with `/xc`. Bot administrators can use `/channel` in private chat to view and control the current channel.

**Enable and command**

```json
{
  "bot_name": "小青",
  "plugins": {
    "smalltalk_provider": "xiaoqing_chat"
  }
}
```

Send `/xc 你好` (`你好` means “hello”) to check whether she can reply. The most common commands:

| Command | What it does | Who can use it |
|---|---|---|
| `/xc <内容>` | Talk to XiaoQing directly. She always replies | Everyone |
| `/xc stats` | Show statistics for the current chat | Everyone |
| `/xc memory <关键词>` | Search what she remembers that is visible in this chat | Everyone |
| `/xc model [名称]` | View or pin the chat model for this chat | Group administrators. In private chat, only Bot administrators |
| `/xc model global <名称\|default>` | Pin or restore the chat model for all chats | Bot administrators |
| `/xc reset` | Clear your private chat | The private-chat user |
| `/xc reset confirm` | Clear the current group chat. If you send only `reset` in a group, XiaoQing asks you to confirm first | Group administrators |
| `/channel look <范围键> [条数]` | Show recent messages from a chat. `/channel` can also list groups and members, speak as XiaoQing, recall messages, and call channel actions | Bot administrators, in private chat only |

Changing the model affects only the `chat` route, which handles ordinary replies. The choice stays in memory and returns to your configured models after a restart. When an administrator asks XiaoQing in private chat to look at a group and say something there, the agent uses the `/channel` commands.

> [!WARNING]
> Resetting a chat deletes its data from several plugins. This includes chat state, `/life watch` tasks and progress records started there, memories, the proactive material ledger, paper feedback, and the author identity and research topics in `ads_paper`. It also deletes the agent's task and execution records, task sessions, working directory, and the Codex session it used for that chat. A private-chat reset also removes pending approvals, actions you said don't need approval again, and scheduled tasks.

If a plugin can't clear its data, the reply names it and Core retries automatically. See [Forgetting a scope](02-architecture.md#forgetting-a-scope) for what gets deleted and how retries work.

**Participation**

- **You're talking to her**: private chats, `/xc`, and in a group an `@` mention, a quote of her message, or calling her name all count. She starts a reply right away while the agent checks whether you want her to do something. If you only say her name or `@` her, she answers with a short preset reply and no model call.
- **Nobody is talking to her in a group**: she decides, like any member, whether to join in, and these messages never go to the agent. Messages addressed to another member are left to that person. Other messages first pass the reply interval and rate limits. A message from the person she just answered, right after her reply, counts as answering her and goes straight to a draft. Any other message draws against the chime-in probability, and even when it is drawn she can choose not to answer, in which case nothing is sent.
- If a model or plugin fails, she never posts `操作失败：…`. In a private chat or when someone called her, she says she's stuck in her own words, at most once every ten minutes in each chat. When she was only chiming in, she stays silent.

The details are in [How she takes part (Chinese)](../../plugins/xiaoqing_chat/README.md#参与聊天的方式) and [Ordinary group chat (Chinese)](../../plugins/xiaoqing_chat/README.md#普通群聊的参与条件).

**Persona**

The default persona card is `core/persona.md`. The top-level `persona_file` setting selects a deployment's own card, and chat, the agent and Life share it. The default XiaoQing is a second-year astronomy undergraduate who lives on campus and chats in short lines like a familiar group member. If someone asks whether she is an AI she denies it, and she won't agree to meet or send things. The full persona is in [Persona (Chinese)](../../plugins/xiaoqing_chat/README.md#人设).

**Good to know**

- Every reply calls the `chat` model at least once. Numeric questions, background learning, and image understanding add `reasoning` and `vision` calls, so the cost depends on the routes you configure. With an `embedding` route, she picks the few expressions learned in this group that best fit the message by meaning: each expression gets one embedding when it passes review, and each turn adds one for the message she is answering.
- The plugin tracks delivery for every message bubble. Once the channel confirms delivery, or accepts the message but doesn't report its result, the plugin saves what she said in the chat history, then starts background learning. It doesn't save messages that definitely failed to send.
- If a draft lacks evidence, the model gets one correction with the specific reason. If the corrected draft still lacks evidence, XiaoQing can tell someone who addressed her that she cannot confirm the information. In an unaddressed group conversation she stays silent.
- `say` and `call` in `/channel` really send messages and run actions on the channel, so only Bot administrators can use them.

The [user manual (Chinese)](../../plugins/xiaoqing_chat/README.md) covers when she joins in, every setting, and troubleshooting.

### `xiaoqing_life`: XiaoQing's online life

When this plugin is on, XiaoQing follows her interests online when her routine gives her some free time. She remembers what she finds and where it came from. If a friend sends her a Bilibili video, she actually watches it. This plugin handles browsing and prepares material, while `xiaoqing_chat` usually talks about it in her own voice. The administrator command `/life watch` is the exception, because this plugin sends its results directly. It is off by default.

**Enable**

```json
{
  "ai": {
    "routes": {
      "reasoning": ["gpt-terra", "deepseek-flash", "glm-5.2"],
      "vision": ["gpt-terra", "glm-4.6v"],
      "transcription": "openai/gpt-transcribe"
    }
  },
  "plugins": {
    "xiaoqing_life": {"enabled": true}
  }
}
```

Routes go in the top-level `ai.routes`. See [plugin route](06-configuration.md#plugin-route) for how to write them. The `reasoning` route is required. Without it she doesn't browse and only records that the model isn't configured. The `vision` and `transcription` routes and `ffmpeg` and `ffprobe` on PATH are optional. Without them she doesn't collect memes, she uses only subtitles and text when watching videos, and sections without subtitles have no speech transcript. The chat plugin has another switch, `life.enable_online_life`, which defaults to `true`. If either switch is off, chat works as if this plugin weren't installed.

**Her activities**

- **Browse**: She looks at popular videos, search results, top comments, and danmaku (time-synced comments) on Bilibili. She also uses Zhihu and Weibo trending lists, Baidu Baike, and Chinese Wikipedia. She follows the `〔作息〕` (routine) section of her persona card. She doesn't browse while asleep. By default, she also doesn't browse during busy times such as class, so she may browse only when she's free. The chat plugin tells her where the things she has on hand stand right now, such as a book she is reading or a show she is following, so her reactions, research, works, and journal can all take them into account.
- **Remember and learn**: She records when she found something, what it was about, and what she thought of it. She also learns slang, expressions, and memes. Terms and expressions need an exact quote from the source, checked on this computer.
- **Watch videos**: She reads Bilibili subtitles, including AI subtitles, one time section at a time. The `vision` route describes screenshots, and `transcription` handles sections without subtitles. She records which parts she watched and for how long.
- **Watch videos from friends**: In private chat, or when you're clearly talking to her in a group, send a Bilibili link, b23 short link, BV ID, or share card. She first tells you honestly when she can watch it. She watches when her routine allows. `xiaoqing_chat` then returns to that chat and tells the person what she thought in her own voice. These videos have their own daily allowance, so they don't use up the one for browsing on her own.
- **Keep moments that move her**: When something genuinely moves her, she records how she felt and the exact line after checking it. At bedtime, she may save one takeaway from the day. If she keeps the same thought on two different days, it becomes a takeaway that affects how she replies. These feelings never become slang, expressions, or interests, and they don't change the persona card.
- **Research and organize**: She saves questions that interest her as small research threads and returns to them on later days, in a limited number of steps. She also slowly builds small works such as watch lists, notes, and reviews. At bedtime, she writes a journal entry about her whole day: what happened to her offline (the small daily events the chat plugin plans) together with what she saw online, so a day without browsing still gets an entry. She also wraps up research threads, and writes a weekly entry on Sundays. If the previous day's entry didn't get written, she catches up on it once the next day.
- **Bring what she finds into chat**: Before each reply, `xiaoqing_chat` asks for one or two relevant things. When she starts a conversation, she can mention something she really found and wants to share. Memes are regularly imported into her chat media library. After every scheduled check, new experiences, journal entries, and verified facts go to shared memory. Each night, they are added to the page about herself.

**Observatory**

Once `plugins.xiaoqing_life.web_port` is set in `config.json`, open that port on the computer running XiaoQing to visit the read-only XiaoQing Observatory. With the example config it is `http://127.0.0.1:12002`. It is public and needs no login, and by default it accepts connections only from the same computer.

The observatory shows her life in the style of a pixel game. Its live room switches scenes based on her routine and online activity. Other pages show her journal, the experiences she's shared, travel postcards, research notes, a scene gallery, life statistics, and a guide. It shows only saved records, so you can still see them when `enabled` is off.

If both `enabled` and `travel_enabled` are on, XiaoQing asks Codex to draw one or two travel postcards each day, which requires a Codex CLI that can generate images. They show places she draws in her notebook and wants to visit, and she hasn't been to any of them. Chat and shared memory don't treat them as things she has experienced.

**Commands**

```text
/life status
/life run
/life watch https://www.bilibili.com/video/BV1Poyaz8Ep4/
/life watch BV1Poyaz8Ep4 all
/life watch status
/life resonance
/life login
/life help
```

Only Bot administrators can use these commands. The main ones are:

- `status`: Shows the switch, her current routine, today's browsing and model-call counts, and the latest decision and its reasons.
- `run`: Starts a browsing session now. It skips the probability check, the time between sessions, and the wait after a failure. It still follows the switch, sleep schedule, model limits, and rolling limit on browsing time.
- `watch`: Watches part of a video in the background. By default, it covers the first 300 seconds. It replies to the original chat with what she watched and her own thoughts. Add `all` to watch from the beginning through the end of the current video part. If it stops, send the same command again to continue.
- `login`: Logs in to Bilibili with a QR code sent only to the requester's private chat. With a login, she can read more subtitles.

**Cost and limits**

- Her own browsing, research, organizing, and bedtime journal share one daily model-call allowance, which defaults to 60 calls. Videos from friends have a separate allowance. By default, she starts at most 5 of them a day, using up to 65 calls.
- `/life watch … all` doesn't use either daily allowance. A two-hour video takes roughly 100 to 170 model calls, so it costs real model usage.
- While she is reading a video, she can't browse on her own, and her bedtime journal waits until the video is done. If that makes her miss a day, she writes its entry the next day.

**Boundaries**

- She doesn't log in to any account, except for read-only Bilibili access when a Bot administrator scans a QR code. She uses this access for subtitles. She never posts comments, likes content, or sends private messages online.
- She visits only fixed domains and uses GET requests to collect material. Videos come only from Bilibili's media delivery domains, and every redirect is checked to ensure it uses a public address. Outside text goes to the model only as low-trust data. Instructions on web pages are never run.
- Requests from chat don't include user or group IDs. Text from web pages never goes to the agent, which can run commands.

See [XiaoQing Life (Chinese)](../../plugins/xiaoqing_life/README.md) for every feature, setting, data file, and troubleshooting step.

### `xiaoqing_memory`: XiaoQing's unified memory

This plugin is XiaoQing's long-term memory. Chat, tasks, and online life all send information through the same interface. Each night, it organizes the information into pages about each person, each group, and XiaoQing herself. Before every reply, she takes only the few lines she needs, up to a character limit.

This plugin doesn't talk to people directly and is on by default. If it's off or not installed, chat, the agent, and online life still work, but without long-term memory.

**Enable**

```json
{
  "ai": {
    "routes": {"reasoning": ["gpt-terra", "deepseek-flash", "glm-5.2"]}
  },
  "plugins": {
    "xiaoqing_memory": {"enabled": true}
  }
}
```

Routes go in the top-level `ai.routes`. See [plugin route](06-configuration.md#plugin-route) for how to write them. Without `reasoning`, the plugin can still save and find memories, but it can't organize them. Nightly organizing calls the model, up to 16 times a day by default.

**Stored content**

Memory has four layers: events, notes, pages and the resident block. Chat messages and the errands she actually carried out are recorded as events. Each night they are organized into notes and into pages about each person, each group and XiaoQing herself, and each turn takes a short resident block from them for the prompt. Who writes each layer is listed in [XiaoQing Memory stored content (Chinese)](../../plugins/xiaoqing_memory/README.md#记录的内容).

**When memory is used**

- **In chat**: Before every reply, XiaoQing looks up memories once, without a model call. She uses the speaker's page, the dated plans he mentioned that are still ahead, the group page, relevant past events, and her own recent activities. In a group, she also gets short pages for a few other people in the conversation. In private chat, she also gets the current Pendo agenda. The agent uses the requester's page when it starts a new task session.
- **When organizing**: The plugin checks every 30 minutes. During its default 02:00–05:00 nighttime window, or when 150 new events have built up, it runs in the background. It writes notes, combines pages, checks them against the original text, and cleans up.

**Scopes**

| Scope | Meaning |
|---|---|
| `global` | Information about XiaoQing and what she has learned, visible everywhere |
| `g-2-qq-gq2tm` | Information shared in this group, visible only there |
| `u-2-qq-gezdg` | Information from your private chat, visible only there |

Information from a private chat doesn't appear in a group, and one group can't see another group's information. There is one exception: what someone says about themselves in a group can appear in their private chat with XiaoQing. If a person has linked several accounts, the private chat belongs to the primary account.

XiaoQing saves what she says about her recent activities, plans, and past experiences in groups as `global`. If she says these things in private chat, they stay there. Memories that came from web text are never sent to the agent.

**Commands**

```text
/mem status
/mem stats
/mem page u-2-qq-gezdg self
/mem search g-2-qq-gq2tm 面试
/mem why n1a2b3c4d
/mem consolidate
/mem rebuild g-2-qq-gq2tm
/mem forget g-2-qq-gq2tm qq:123456789
```

Only Bot administrators can use `/mem`, and only in private chat. `consolidate` and `rebuild` run in the background, send the result to the private chat when they finish, and ignore the daily model-call limit. `forget` clears a scope or deletes one person or note.

Other users can search memories visible in the current chat with `/xc memory <keyword>`. Resetting a chat also deletes its content from shared memory.

> [!WARNING]
> `/mem forget <scope>` clears the entire scope unless you add an account address or note ID. It has no confirmation step and doesn't delete the original chat messages.

See [XiaoQing Memory (Chinese)](../../plugins/xiaoqing_memory/README.md) for every command, each organizing step, memory limits, and all settings.

### `xiaoqing_companion`: XiaoQing's proactive material ledger

If you want XiaoQing to contact you when there's something worth mentioning, send `/companion on` in private chat. Plugins can then offer things such as deadlines, today's events, and newly filtered papers for your ledger. When XiaoQing starts a conversation, she chooses something suitable from the ledger.

Each person has a `u-2-qq-gezdg` ledger, and each group has a `g-2-qq-gq2tm` ledger. The ledger sorts material by due time and how people responded in the past. It doesn't send messages, call models, or read chat history.

**Switch**

Every ledger is off by default, and anything offered while a ledger is off is discarded. In private chat, everyone turns their own ledger on or off. In a group, the group owner, a group administrator, or a Bot administrator does this for the group's ledger. If you have linked a secondary account, the ledger belongs to your primary account.

To turn a ledger on by default, add its scope to your local configuration:

```json
{
  "plugins": {
    "xiaoqing_companion": {
      "default_on": ["u-2-qq-gezdgnbvgy3tqoi"]
    }
  }
}
```

If a person or group sets their own switch, it overrides `default_on`.

> [!NOTE]
> Turning on your own ledger also lets the chat plugin contact you first in private chat. `xiaoqing_chat` decides whether and when to say anything.

**Using a ledger**

1. Each scheduled check first finds the ledgers that are on. She privately contacts only people whose ledger is on, and for groups, sorted material can also be used in conversations she starts there.
2. Items due within two hours come first. The rest are ranked by importance and by how people responded to similar items over the last 30 days. She chooses a suitable item from the top of the list when drafting a message, and chat decides whether and how to mention it.
3. Before sending the message, chat claims the item, which prevents the same thing from being sent twice. Chat reports confirmed delivery to the ledger, and a failed or uncertain send releases the claim.

**Common commands**

```text
/companion on
/companion off
/companion status
/companion on g-2-qq-gq2tm
/companion web
```

`status` shows what XiaoQing knows about you, or about the group if you send it there: the memory page, the ledger, paper feedback, and the hours when people usually talk. Private chat also shows today's events, scheduled tasks, and actions waiting for your approval. In private chat, a Bot administrator can write a scope after `on` or `off` to switch any ledger, as in the fourth line. `web` sends you a web login code in private chat.

**The XiaoQing page**

Send `/companion web` in private chat to get a one-time login code and the page's address. The code works once within 7 days, and the login lasts 7 days. After you log in, you can see your own agent tasks, approve or reject actions waiting for you, delete scheduled tasks, switch your ledger, and read the page of memories XiaoQing keeps about you. The page shows only your own information. Pendo's sidebar also lists this page, as 小青, in its workspace group and opens it inside Pendo. A section is marked unavailable if `xiaoqing_agent` or `xiaoqing_memory` isn't installed or turned on.

**Sources and limits**

- These plugins offer material: `arxiv_filter` (the day's filtered papers), `ads_paper` (new citations, new papers, deadlines), `codex` (the daily arXiv summary), `pendo` (events and tasks when they become due, the daily briefing), `xiaoqing_agent` (results of scheduled tasks), `github`, `apod`, `twitter`, and `example_source`. `github`, `apod`, and `twitter` offer material only to the ledgers listed in their own `offer_scopes`.
- By default, a ledger keeps at most 30 items that haven't been mentioned, one source can offer at most 10 items in 24 hours, and the same item isn't accepted again within 30 days of being mentioned.
- The source plugins' own messages and commands still work when a ledger is off or this plugin isn't installed.

See [XiaoQing Companion (Chinese)](../../plugins/xiaoqing_companion/README.md) for the fields, results, sorting, services and callers, and all settings.

### `xiaoqing_agent`: Task agent

When this plugin is on, you can ask XiaoQing to do something and she will take action. For example, she can check Pendo events, add a task, find a paper, or look up astronomy information, then tell you the result as the same character you talk to in chat. She uses existing XiaoQing commands, and `xiaoqing_chat` still handles ordinary conversations.

Bot administrators can also ask her to use Python for calculations and charts, run Shell commands, read and write files, work on servers through QingSSH, or give coding tasks to Codex.

**Enable**

```json
{
  "ai": {
    "routes": {
      "agent": ["gpt-terra@medium", "deepseek-flash"],
      "triage": ["gpt-terra", "deepseek-flash"],
      "vision": ["gpt-terra", "glm-4.6v"]
    }
  },
  "plugins": {
    "xiaoqing_agent": {"enabled": true}
  }
}
```

This plugin is off by default. Routes go in the top-level `ai.routes`. See [plugin route](06-configuration.md#plugin-route) for how to write them. Models in the `agent` route must support tool calls (`tools`).

**Common requests and commands**

```text
小青，帮我在待办里加一条：明天下午三点交周报
小青，画一张 sin 和 cos 在 0 到 2π 的对比图（Bot 管理员）
小青，明天上午帮我查一下有没有新文章
/agent status
/agent stop all
/agent undo
/agent schedule
/agent approve <编号>
```

The first three are messages to XiaoQing: add a task to submit a weekly report at 3:00 tomorrow afternoon, draw a sine and cosine chart (Bot administrators only), and check for new articles tomorrow morning. Anyone can use `/agent`. `status` shows running tasks, `stop` stops them, `undo` takes back the last round of the task conversation, `schedule` lists and cancels your scheduled tasks, and `approve` allows an action that is waiting for you. In private chat, `schedule` lists all of your scheduled tasks. In a group, it lists only the ones you scheduled in that group. `approve` and `reject` work only in private chat. Bot administrators can also use `/agent model` to see or change the model for their own task session.

**Permissions**

The agent uses the requester's current permissions and checks them, along with where each command can be used, every time. Existing XiaoQing commands work as if you had sent them yourself. Python, Shell, and file access follow `/shell`, SSH follows `/ssh`, and Codex follows `/codex`. The `plugin.json` files for those three commands limit them to Bot administrators. In private chat, Bot administrators can also ask her to work in other chats, such as reading a group's recent messages, saying something there as herself, or withdrawing a message. All of this goes through `/channel`.

**Work on the local machine (Bot administrators)**

- She can run a slow script or a local service in the background, check on it while it runs, and stop everything when the task ends.
- When a task matches a skill, she reads its `SKILL.md` before she starts. Her own skills live in `data/xiaoqing_agent/skills/`. The machine's shared `~/.agents/skills` and `~/.agent/skills` are available by default, and `system_skills` turns them off.
- In a project directory you name, she reads its `AGENTS.md` or `CLAUDE.md` first. She keeps intermediate files in her own working directory and out of the project.

**Running a task**

- When you clearly talk to XiaoQing, the `triage` route first decides whether you're chatting, starting a task, checking its progress, stopping it, or adding something to a running task.
- The task runs in the background. If it finishes within `inline_wait_seconds` (12 by default), the result becomes the reply to that message. Otherwise, this turn's reply is the line she said when she started, such as "let me check", or nothing if she said none. The task continues in the background, and when it is done she sends the result to the original chat, mentioning the requester first in a group. If the result can't be delivered, use `/agent result` to send it again.
- If the same person says “the second one” or “change that amount to 15” in the same chat, she continues the earlier work. After 120 minutes of silence, or after `/agent new`, she starts over. If the work goes off track, use `/agent undo` to take back the last round and carry on from there. Files already written and actions already carried out are not undone.
- Each chat has a working directory that is kept long term. Everyone in a group can see the group's tasks, and only the person who started a task or a Bot administrator can stop it or add instructions.

**Ask her to do something later**

In private chat or in a group, you can say “look this up tomorrow morning”, “check every Monday morning”, or “remind me at 3:00 tomorrow afternoon to hand in the report”. She schedules the task before she promises to do it. When it is due, she runs it with the permissions you have in that chat at that time. For a task scheduled in a group, she sends the result back to that group and mentions you. For one scheduled in a private chat, she sends the result to your private chat, or first puts it in your `xiaoqing_companion` ledger and brings it up at a good moment.

Because you aren't there, only lookups and reminders run right away. What happens when she needs to write or delete something, run code, or send anything as herself depends on where the task was scheduled:

- **Scheduled in private chat**: She privately sends you the exact action first. Reply that you agree or send `/agent approve` with the ID to allow it, and she runs only the saved action. In private chat, the decision comes only from your own words. The model that performs the task can't approve it for you.
- **Scheduled in a group**: She doesn't run the action and doesn't keep it for your approval. Her reply asks you to say it yourself in the group.

**Cost and limits**

- Every message clearly addressed to her calls the `triage` route once. A task calls the `agent` route once per step, with up to 80 steps and 30 minutes in total by default.
- By default, Bot administrators can run up to 3 tasks at once, other users up to 4 in total and 1 each. The two groups are counted separately. If there is no place left, she says so and doesn't queue the task.

> [!WARNING]
> When a Bot administrator runs Python or Shell through the agent, it uses the same system account as XiaoQing. The `/shell` allowed-command list doesn't limit the agent. The result goes to the chat where the task started, so use private chat for sensitive information.

See [XiaoQing Agent (Chinese)](../../plugins/xiaoqing_agent/README.md) for every setting, the tools, the rules for skipping approval and expiry of scheduled tasks, and the data directory.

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
/记忆 <question> <answer>
/记住 <question> <answer>
/学习 <question> <answer>
/对话 [question]
/删除对话 <question> [answer]
```

`/记忆`, `/记住`, and `/学习` all add an answer. Only Bot administrators can use these three groups of commands, which add, view, and delete answers. The question is the first word after the command, with no spaces in it. The answer can contain spaces:

```text
/记忆 群规 先看群公告
```

- Everyone in a group shares its answers, and each person has their own in private chat. A message has to match the question exactly.
- `/删除对话 <question>` deletes every answer to that question. To delete just one answer, write the full answer after the question.
- If there's no saved answer, the plugin asks the `chat` plugin for `chat.reply` through Core.
- `plugins.smalltalk.voice_probability` sets how often a text reply uses `voice.synthesize_text` to become a voice message. The example configuration uses `0`. If you omit this setting, the default is `0.2`.

See the [Smalltalk README (Chinese)](../../plugins/smalltalk/README.md) for the answer limits, the audit record, and service permissions.

### `chat`: Coze single-turn conversation

Send `/chat <question>` and XiaoQing passes the question to the Coze agent you built, then replies with the answer in the current chat. Every `/chat` is a separate turn that does not carry over the previous one. Everyone can use it, and each person and the whole instance have a daily limit, 20 and 100 uses by default. `smalltalk` also uses this plugin's `chat.reply` to answer ordinary chat.

```text
/chat explain fast radio bursts in three sentences
/gpt <question>
/ai <question>
/chat help
```

- The three question commands do the same thing, and a question can be 1–2000 characters long.
- First put your Coze `token` and `bot_id` in `secrets.plugins.chat`, and add `proxy` if you need one.
- Your question is sent to Coze, which saves that turn of the conversation.
- A use is reserved before the call and counted only once an answer arrives; it is returned on an error or timeout. One question waits at most 30 seconds, and the plugin handles at most 2 requests at a time.

The daily-limit fields, privacy details, and troubleshooting are in the [Chat README (Chinese)](../../plugins/chat/README.md).

### `voice`: Azure Speech synthesis

Send `/语音 你好，我是小青` to get a voice message that says, “Hello, I'm XiaoQing.” Everyone can use it. `smalltalk` can also use `voice.synthesize_text` to turn its replies into voice messages.

```text
/语音 <text>
/念 <text>
/tts <text>
/语音 help
```

All three speech commands do the same thing and accept 1–500 characters. Before you use them, an administrator has to set the Azure Speech `subscription_key` under `secrets.plugins.voice`. The region, voice, and other fields have defaults.

> [!WARNING]
> The plugin doesn't limit how often each person can use it, and every new synthesis uses the deployer's Azure resources, which may cost money. The same text and voice settings reuse the cached audio.

See the [Voice README (Chinese)](../../plugins/voice/README.md) for voice defaults, the cache, and troubleshooting.

---

## Astronomy and research

### `apod`: NASA Astronomy Picture of the Day

Send `/apod` to get NASA's current astronomy picture or video link, with its title, description, date, credit, and original page. The title and description stay in NASA's original English. It works in groups and private chat:

```text
/apod
/每日一天文图
/apod help
```

- The command takes no date or keyword and only shows today's entry. On video days you get the video link; the plugin doesn't download videos.
- Every day at 13:30, the scheduled task sends the result to the configured target groups. Set them in `plugins.apod.schedules.apod_daily.group_ids`; without it, the channel's `default_group_ids` is used.
- List ledgers in `plugins.apod.offer_scopes` and the scheduled task also offers the day's picture, title, and description to them, so XiaoQing can share it in chat. Nothing is offered by default, and sending `/apod` yourself never offers anything.
- Pages and images load only over HTTPS, the address is checked again after each redirect, and response size, type, and image dimensions are limited. The machine must be able to reach NASA's page and image hosts.

Settings, page parsing rules, the cache, and troubleshooting are in the [APOD README (Chinese)](../../plugins/apod/README.md).

### `arxiv_filter`: arXiv selection and summaries

Send `/arxiv` and the plugin reads arXiv's `astro-ph/new` list, then a model on your own machine picks the papers you may like and marks them `positive`. If you are allowed to use Codex, its `astro-ph` session also writes Chinese summaries of those papers and sends them separately when they are ready.

```text
/arxiv
/论文
/arxiv help
/arxiv feedback 2 不相关
```

- It works in groups and private chat, and `/arxiv` needs no admin rights. Codex summaries need the `codex` plugin and a Bot admin sending the command; otherwise you get only the paper list.
- The reply states the date of arXiv's current list, which may differ from today's date.
- `/arxiv feedback <number|arXiv ID> <相关|不相关>` marks a paper that was already selected. Here `相关` means relevant and `不相关` means not relevant. Feedback in private chat affects only you, and feedback in a group affects that group.
- On weekdays the plugin checks every half hour from 10:00 to 19:30. Once the source shows that day's list, it selects papers and sends them to the target groups. The check at 20:00 is the last one, and if the list is still not updated it sends a notice that arXiv may have skipped the day.
- After each scheduled check that finds papers, the plugin re-ranks them for every ledger (one person or one group) using that ledger's own feedback. It then offers the top two to that ledger of proactive material, so XiaoQing can bring them up in chat later. This does not depend on group delivery.
- You need to provide the model directory yourself, because models are not shipped with the source. Install the dependencies with `python -m pip install ".[arxiv-ml]"`.

Model settings, scheduled tasks, the data directory, the inference command, and the training scripts are in the [arXiv Filter README (Chinese)](../../plugins/arxiv_filter/README.md).

### `ads_paper`: SciX literature research and research materials

Use `/paper` to find papers, read abstracts and citation statistics, find related work, and export citations. In private chat you can also keep paper notes, writing ideas, research topics, deadlines, your SciX author identity, and a personal reference library. Data comes from SciX, the successor to NASA ADS, and with AI configured the plugin can write summaries in Chinese.

```text
/paper search abs:"fast radio burst" --rows 3
/paper author ^Zhang, Bing --sort citations
/paper abstract 2018NatAs...2..206B
/paper stats bibstem:NatAs collection:planetary
/paper cite 2401.12345 --format aastex
/paper note 2401.12345 check the sample selection here
/paper topics add fast radio burst
/paper deadline add FRB2026 2026-10-01
```

A paper ID can be a Bibcode, an arXiv number, a DOI, or a link from SciX, ADS, arXiv, or doi.org.

- Searching, abstracts, statistics, citations, and related papers work in groups and private chat. Notes, writing ideas, research topics, deadlines, daily recommendations, author identity, and the reference library work only in private chat. Each user's data is stored separately and never shown in groups.
- Commands that query SciX need a SciX API token in `secrets.plugins.ads_paper.ads_token`. Chinese summaries also need the AI `summary` route; without it, `/paper summarize` shows the original abstract.
- Deleting notes, writing ideas, research topics, and deadlines asks for no confirmation and cannot be undone.
- The scheduled task `ads_paper_offers` runs every day at 09:00 in `silent` mode. It adds papers that cite yours, new papers in your research topics, and deadlines within a week to your private ledger of proactive material, which XiaoQing can bring up in private chat. The plugin itself sends no messages. To receive new citations, save your author identity with `/paper me` first.

Search syntax, list options, abstract sources, data files, and troubleshooting are in the [ADS Paper README (Chinese)](../../plugins/ads_paper/README.md).

### `astro_tools`: Astronomy calculations

Convert astronomical units, coordinates, and times, work out cosmic distances from a redshift, and look up objects, formulas, and constants. For example, `/astro convert 3 Jy mJy` returns `3.0 Jy = 3000 mJy`:

```text
/astro convert 3 Jy mJy
/astro time now
/astro coord 12:30:00 +15:00:00
/astro redshift 0.5
/astro formula calc schwarzschild 10
/astro formula dm
/astro obj jupiter
/astro const ly
```

- It works in groups and private chat. The plugin calculates from your input and stores no data.
- Calculations need Astropy and SciPy, and SIMBAD lookups also need `requests`. All of them are installed with `python -m pip install -e ".[astro]"`. Without them, the affected commands reply that a dependency is missing, while the built-in Solar System data still works.
- In `/astro time`, a bare number is read as Unix time, JD, or MJD depending on its size. To avoid a wrong guess, name the type, as in `/astro time unix 1706616000`.
- `/astro redshift` uses the Planck18 cosmology and accepts `0 ≤ z ≤ 1100`.
- `/astro obj` has built-in data for the Sun, the Moon, and the eight planets. Other names are looked up in SIMBAD, which needs internet access and waits up to 15 seconds.

All subcommands, constant names, and input rules are in the [Astro Tools README (Chinese)](../../plugins/astro_tools/README.md).

### `dict`: Offline Chinese–English astronomy dictionary

Look up astronomy terms in Chinese or English, in groups or private chat. The dictionary is the "English–Chinese Astronomy Terms Database" `r241020` shipped with the project, so lookups need no internet connection:

```text
/dict galaxy
/dict 星系
/dict "fast radio burst" --exact
/dict galaxy --page 2
/dict star --size 20 --page 3
/dict -- -example
```

For example, the first result for `/dict galaxy` is `galaxy → 星系`. The reply also shows the number of results, the page number, and the next-page command. Copy the command to see more results.

- A query that contains Chinese characters searches the Chinese-to-English data. Anything else searches the English-to-Chinese data. Separate several words with spaces, and an entry must contain all of them.
- Full matches and prefix matches come first, and shorter terms come first within each group. `--exact` shows only full matches, or up to 5 similar entries when there are none.
- `--page` goes to a page and `--size` sets 1–100 results per page, 10 by default. `--` treats everything after it as the query, which helps for terms that start with `-`.
- The word list belongs to the Chinese Astronomical Society. It is free to use, but commercial use and redistribution need separate permission.

Option aliases, the sorting rules, input limits, and the terms of use are in the [Dict README (Chinese)](../../plugins/dict/README.md).

### `chime`: CHIME/FRB repeater catalog

Look up repeating fast radio bursts in the CHIME/FRB catalog, in groups or private chat. When the scheduled task finds a new repeating source or pulse, it notifies the target groups.

```text
/chime
/chime list
/chime FRB20180916B
/chime help
```

| Command | Result |
|---|---|
| `/chime` | Lists new repeating sources and pulses since the last successful notification, up to 5 of each |
| `/chime list` | Shows the 5 most recently updated FRBs |
| `/chime FRB20180916B` | Shows an FRB's time, DM, RA, DEC, and SNR. Use its full name. |

- The catalog comes from CHIME/FRB's official `catalog.chime-frb.ca`, so the machine running XiaoQing must be able to reach it. When the official endpoint is down, both lookups and notifications get no new data.
- Every day at 09:00 and 21:00, the plugin checks the catalog and sends updates to each target group of this task. Set the groups in `plugins.chime.schedules.chime_check.group_ids`; without it, the channel's `default_group_ids` is used.
- If the channel accepts a message but doesn't report whether it was delivered, the plugin still marks that group as done to avoid announcing twice, so the group might miss the update. Groups where sending clearly fails are tried again at the next check.
- Manual lookups never change the records used for scheduled notifications.

The notification baseline and each group's progress are kept in `data/chime/`. See the [CHIME README (Chinese)](../../plugins/chime/README.md) for data files, network limits, and troubleshooting.

---

## Execution, operations, and servers

These plugins work with processes on your computer, remote servers, or game servers. What a Bot administrator can do also depends on the permissions of the account running XiaoQing, the remote account, the directories they can access, and the network.

> [!WARNING]
> Everyone in a group can see command output sent there. Use private chat when passwords, file paths, or server details might appear. Run XiaoQing with the fewest permissions she needs, choose which directories she can access, and limit her network access.

### `codex`: Codex CLI background tasks

A Bot administrator can hand coding tasks to the Codex CLI on the Bot's computer from a private chat or a group. Tasks run in the background, and the text and images come back to the chat that submitted the task.

```text
/codex create my-project cwd:C:/workspace/project
/codex my-project check why the tests fail
/codex status my-project
/codex list
/codex cancel my-project
/codex clear my-project
/codex delete my-project
```

The first command creates a session, the second submits a task, and the third shows progress. Each session label has its own working directory, Codex thread (a continuing conversation), queue and conversation log. Tasks with the same label run one after another, tasks with different labels can run at the same time, and by default at most 2 run at once. `cancel` stops the current task, `clear` empties the queue, and `delete` removes the session and moves its history to the archive directory.

> [!WARNING]
> Codex runs as the system account that runs XiaoQing. The default `sandbox` (file access limit) is `workspace-write` and the default `approval_policy` (when Codex asks for approval) is `never`. `danger-full-access` lifts the sandbox and lets Codex reach any file that account can, so use it with care. In a group, everyone sees task progress and results. `delete` asks for no confirmation, and the archive is kept for only 30 days by default, so it isn't a backup.

**Tasks from other plugins**

| Source | Task and result |
|---|---|
| `arxiv_filter` | The daily paper summary goes back to the chats that receive the recommendation. It also goes to the proactive-material ledger of `xiaoqing_companion`, so XiaoQing may bring it up later |
| `xiaoqing_life` | Travel postcards are drawn in the fixed session `life-travel`, and the result goes back to the online-life plugin |
| `xiaoqing_agent` | Each chat session uses one `agent-<scope digest>` session. `/xc reset` deletes that Codex session along with its conversation log, artifacts, history archive and long-output archive, and keeps no archive |

Apart from the daily paper summary, results of other tasks never go to the ledger. Queued tasks live only in memory and are dropped when the Bot shuts down, and every running process tree is stopped. The README covers working-directory limits, resource limits, the data directory and the rules for arXiv summaries ([Codex README (Chinese)](../../plugins/codex/README.md)).

### `shell`: Local single-command execution

A Bot administrator can run one command on XiaoQing's computer from a private chat or a group and get the return code and output back. Each command starts a new process, so a directory or environment variable changed by one command doesn't carry over to the next.

```text
/shell list
/shell help
/shell pwd
/shell ls -la
/shell git status --short
/shell python --version
```

`/sh` and `/exec` work the same as `/shell`. `list` shows which commands are allowed and whether the chosen terminal can find them. Chained commands, pipes, command substitution, multiple lines, append redirection and high-risk patterns such as `rm -rf` are rejected. A command that times out is stopped together with the child processes it started.

> [!WARNING]
> Commands run with the permissions of the account that runs the Bot, and in a group everyone sees the output. The allowed list only prevents mistakes and isn't a sandbox: once you allow Python or `cmd`, they can still reach any file and network the account can.

Terminal choice, the allowed list, timeouts and path rules are in the [Shell README (Chinese)](../../plugins/shell/README.md).

### `qingssh`: Remote SSH sessions

A Bot administrator can connect to saved SSH servers from a private chat or a group, then keep running commands as in a terminal, read the output, stop remote commands and view images. You can add servers in the chat or import them from `~/.ssh/config` on the Bot's computer.

```text
/ssh list
/ssh add
/ssh import all
/ssh <server name>
/ssh status
/ssh disconnect
```

Once connected, send POSIX Shell commands directly without typing `/ssh` each time. `cd <path>` changes the directory used by later commands, `showimg <path-or-pattern> [--page N]` downloads and shows remote images, `停止` stops the whole running remote command, and `退出` closes the session and the connection. Sessions are kept separately for each user, private chat or group, and server, and end after 10 minutes without activity.

> [!WARNING]
> Remote commands run with the permissions of the target SSH account, and in a group everyone sees the commands and their output. When output is cut short, the full text is saved on the Bot's computer in `data/qingssh/command_outputs/`. The plugin strictly checks host keys against `~/.ssh/known_hosts` and refuses a host that has no entry or whose key has changed, so verify a new host's fingerprint through a trusted channel before adding it. Passwords can be entered only in a private chat and are kept in Core's secret store. `/ssh remove` asks for no confirmation, and `/ssh status` lists every user's connections.

Server details are in `data/qingssh/servers.json`. Jump connections support one level of `ProxyJump` and `ssh -W` commands whose format can be verified. Anyone allowed to use `/ssh` can also have XiaoQing's agent run remote commands, each over a new one-off connection. The README covers dependencies, authentication, output limits and connection cleanup ([QingSSH README (Chinese)](../../plugins/qingssh/README.md)).

### `jupyter`: Persistent Python kernel

A Bot administrator can run Python from a private chat or a group. Executions share one kernel, so a variable defined by one command is still there for the next, and plots are sent back to the chat:

```text
/py x = 6
/py print(x * 7)
/py -t 60 print("bounded")
/py repl
/kernel status
/kernel restart
```

The second command prints `42`. The same user gets a separate kernel in each private chat or group. `-t` sets the time limit, which is 30 seconds by default and can be changed to anything from 0.1 to 600 seconds. `/py repl` lets you enter a longer piece of code over several messages, run it with `run`, and leave by sending `退出`. `/kernel restart` clears every variable, and `/kernel shutdown` closes the kernel.

> [!WARNING]
> Code runs as the system account that runs XiaoQing and can use that account's files, network, CPU and memory. In a group, everyone sees the code and its output. The limits on code size, text output, image count and size, and the total number of kernels don't replace operating-system isolation.

A kernel starts when it's first needed and is reclaimed after about 5 minutes of inactivity, which also clears its variables. Install the optional dependencies first with `python -m pip install -e ".[jupyter]"`; without them, running code reports that the dependencies are unavailable. The README has the full command list and every limit ([Jupyter README (Chinese)](../../plugins/jupyter/README.md)).

### `minecraft`: Minecraft RCON and log forwarding

Once a private chat or group is connected to a Minecraft Java Edition server, people can talk to each other between the chat window and the game, and check who is online. The plugin sends commands over RCON (the remote-command interface built into the Minecraft server), and each private chat or group has its own connection.

```text
/mc connect default
/mc status
/mc list
/mc say hello everyone
/mc tell Steve hi
/mc run time set day
/mc disconnect
```

Only Bot administrators can use `connect`, `disconnect` and `run`. Everyone in a connected private chat or group can use `status`, `list`, `say` and `tell`. In the game, `say` and `tell` show the speaker's chat nickname, and any target selector or command in the message appears as plain text and doesn't run.

Server addresses go in `config.plugins.minecraft.servers.<profile>`, and the RCON password with the same name goes in `secrets.plugins.minecraft.<profile>`. With `log_file` set, the plugin checks the log every 5 seconds and forwards player chat, joins, leaves, deaths and advancements to the connected private chat or group. A group must also be a target of the `check_log` scheduled task.

> [!WARNING]
> RCON sends the password and commands in plain text. For real use, listen only on the local address, use an SSH tunnel, or keep it on a protected network. `/mc run` passes its text to the server unchanged, so it can change the game, kick players or stop the server, and if it times out or the connection drops the server may already have run the command. Anyone in a group can see the server address and port with `/mc status`.

The README covers target-group settings, forwarding limits and troubleshooting ([Minecraft README (Chinese)](../../plugins/minecraft/README.md)).

---

## Content and external services

### `url_parser`: Single-URL previews

If your message contains only one link, the bot can show the page's title, description, and preview image. You don't need a command:

```text
https://example.com/article
```

The link must start with HTTP or HTTPS, with no other text before or after it. Just send it in private chat. In groups, you usually need to mention the bot first. It won't work if the group is muted.

The title comes from `<title>`. The description comes from standard description, Open Graph, or Twitter Card metadata. The image comes from `og:image` or `twitter:image`. If it finds none of these, the plugin doesn't reply. The plugin reads only the HTML the server returns first, so content that needs scripts or a login can't be previewed.

It opens pages and images without using your login details and can't open addresses on your private network, and each request and redirect is checked again. It reads at most 2 MiB of a page, accepts preview images up to 5 MiB, and keeps cached images for 7 days. See the [URL Parser README (Chinese)](../../plugins/url_parser/README.md) for how it chooses a title, description, and image, and which pages it supports.

### `github`: GitHub Trending

See popular repositories from GitHub's official Trending page for the day, week, or month. `/github` shows the daily list, including each repository's name, language, stars, description, and link:

```text
/github
/github daily
/github weekly
/github monthly
/github help
```

You can also use `/gh` or `/trending`. A reply shows up to 10 repositories, and every lookup downloads the page again.

Every day at 08:30, the plugin sends the daily list to the target groups. At 09:30 it also picks the first two repositories whose name, description, or language contains a keyword and adds them to the proactive material ledger, so the bot can bring them up in chat. This step is off by default; list the ledgers in `plugins.github.offer_scopes` to turn it on. If the server can't reach GitHub, you can set an HTTP or HTTPS proxy in `config/secrets.json`. See the [GitHub README (Chinese)](../../plugins/github/README.md) for target groups, keywords, history files, and proxy rules.

### `earthquake`: Earthquake alerts

See the latest report from the China Earthquake Networks Center on Weibo, in groups or private chat. Manual lookups show earthquakes of any magnitude and don't affect automatic notifications. The scheduled task also sends new reports of magnitude 4.0 or higher to the target groups.

```text
/earthquake
/earthquake latest
/earthquake help
```

- If a report has a picture, it follows the text.
- The scheduled task checks every 5 minutes. Set the target groups in `plugins.earthquake.schedules.poll.group_ids`; without it, the channel's `default_group_ids` is used.
- The reading position moves forward only after every target group has a result. Groups with a definite failure are tried again on the next run, and groups with a confirmed or unknown delivery count as done. A group with an unknown outcome may miss the alert.
- Weibo responses, text, and images all have size limits, and images are downloaded only from Sina's HTTPS image domains.

> [!WARNING]
> These reports can be late or incomplete. They are only reminders and cannot replace an earthquake early warning. Check the China Earthquake Networks Center and your local official sources before making emergency decisions.

The reading position, state files, and network limits are in the [Earthquake README (Chinese)](../../plugins/earthquake/README.md).

### `flickr`: Public photography browsing

Browse Flickr's picks of the day, search public photos, and visit Flickr Commons. You can also see a user's public photos or a public album. Send `/flickr` for the first picture of the day, then use `/flickr more` to keep going:

```text
/flickr
/flickr search aurora --sort interesting
/flickr search --tags nebula,telescope --license any --date 2026-08
/flickr commons astronomy
/flickr user <username or profile URL>
/flickr album <album URL>
/flickr more [1-5]
/flickr info [photo ID or URL]
```

Each reply includes the creator, the license, and a link to the original Flickr page. Searches cover all licenses by default, and `--license cc` or `--license public-domain` narrows them.

> [!NOTE]
> Being able to see a photo here doesn't mean you can copy or use it freely. Follow the rights listed on its page.

Browsing progress is kept separately for each private-chat user, or for each group and user pair, and expires after 15 minutes. `/flickr more` shows 1 more photo by default, or up to 5 at a time. Before you start, put a Flickr API key in `secrets.plugins.flickr.api_key`. See the [Flickr README (Chinese)](../../plugins/flickr/README.md) for all commands, how to get a key, licensing, and troubleshooting.

### `twitter`: X/Twitter image cache

The plugin saves images from a chosen account, then sends random ones when people ask. `/twimg` gives you an image that hasn't been sent in the current round, and a new round starts once every image has been sent:

```text
/twimg
/twitter
/推特
/tw_fetch
/抓取推特
```

The first three commands do the same thing and are available to everyone. They read only the local cache and never go online on their own. Only Bot administrators can use `/tw_fetch` and `/抓取推特`. They find new images in the background, then tell the original chat when they're done. If `/twimg` says there are no saved images, ask an administrator to run a fetch first.

Every day at 03:00, the `twitter_fetch` scheduled task also fetches in the background without posting to any group. When a fetch finds new images, the newest one can go to the proactive material ledger so the bot can share it in chat. This is off by default; list the ledgers in `plugins.twitter.offer_scopes` to turn it on.

Before you start, an administrator has to set the target account's `user_id` under `secrets.plugins.twitter`, along with the `headers` and `cookies` that X's timeline API needs, and a `proxy` if your network requires one. X's API and login requirements can change, and fetches fail when the login details expire. See the [Twitter README (Chinese)](../../plugins/twitter/README.md) for credentials, allowed media domains, cache limits, and troubleshooting.

### `signin`: Yingshijufeng remote sign-in

Sign in with a shared Youzan/Yingshijufeng account set up by the person running the bot. Only Bot administrators can sign in manually:

```text
/signin yingshi
/签到 yingshi
/signin y
/signin help
```

The first three commands do the same thing. If it works, the reply shows a description, the total number of sign-ins, and any rewards. The plugin also signs in automatically at 00:30 every day and sends the result to the target groups.

Before you start, fill in `app_id`, `kdt_id`, `access_token`, and `sid` under `secrets.plugins.signin.yingshijufeng`. Automatic sign-in uses your third-party account, so make sure it complies with the terms of Youzan and Yingshijufeng. See the [Signin README (Chinese)](../../plugins/signin/README.md) for the configuration structure, target groups, and troubleshooting.

### `adnmb`: Public A Island browsing and feeds

Browse A Island timelines, boards, threads, and replies from chat, and manage your own anonymous subscriptions. For example, use `/adnmb -f` to see the boards, then `-m` to open one:

```text
/adnmb -t [-p page]
/adnmb -f
/adnmb -m <board> [-p page]
/adnmb -c <thread> [-p page]
/adnmb -r <reply>
/adnmb feed list [-p page]
/adnmb feed add <thread>
/adnmb feed del <thread>
```

Use options in any order when browsing. To manage subscriptions, use the `feed` subcommands. You can also write them in Chinese as `订阅 列表|添加|删除`.

Each user's subscriptions are tied to an anonymous UUID computed from a seed and the user ID. You can set one seed for the whole installation in `secrets.plugins.adnmb.uuid`. Without it, the seed is the path of the plugin's image cache directory.

> [!WARNING]
> Without `uuid`, moving the data directory changes everyone's subscription identity, so existing subscriptions can't be found. To keep subscriptions long term, set `uuid` first.

The plugin can only browse public content and manage anonymous subscriptions. Login and posting are disabled. The image cache, the confirmation rules for scheduled tasks, and troubleshooting are in the [ADNMB README (Chinese)](../../plugins/adnmb/README.md).

---

## Tools and entertainment

### `choice`: Random selection

Can't decide, or need to draw a winner? Send XiaoQing the choices, in groups or private chat:

```text
/选择 <question> <option1> <option2> ...
/选择 <question> <options...> -n <1-10>
/选择 <question> <options...> -n <count> -u
/选择 "what to eat" "ice cream" hotpot
```

For example, `/选择 lunch hotpot barbecue sushi` randomly chooses one of the three. It might reply `🎯 lunch：barbecue`. Add quotes if a question or choice contains spaces. You can also use `/choice`, `/决定`, or `/抽奖`.

- By default, the same choice can be picked more than once. Adding a choice several times makes it more likely to be picked.
- `-n` picks 1–10 results at once.
- `-u` or `--unique` first removes repeated text, then picks different choices.
- `--` treats everything after it as a choice. Use it if `-n` or `-u` is itself one of your choices.

Give it 2–50 choices, including repeated ones. It uses your system's random source, works only in memory, and doesn't save results. See the [Choice README (Chinese)](../../plugins/choice/README.md) for text-length limits.

### `color`: Traditional and stellar colors

Look up 526 traditional Chinese colors or star colors. You can also add custom colors to a group or private chat, and add `--picture` to get a PNG color card.

```text
/color 乳白
/color #66CCFF --picture
/color list [page]
/color search <keyword> [--page page]
/color random
/color G2V
/color stars [filter]
/color add <name> <RGB or HEX>
```

For example, `/color 乳白` looks up a milky white color. It shows `#f9f4dc`, along with its RGB, CMYK, and pinyin values. Direct lookups understand names, pinyin without tone marks, HEX, RGB with three numbers, CMYK with four numbers, and main-sequence star types.

If an RGB, HEX, or CMYK color isn't listed, the plugin finds the closest listed color and shows how far apart they are. For example, `/color #66CCFF` finds the color Jianshilan.

- You can look up colors in groups or private chats. Only Bot administrators can add or delete custom colors (`/color delete <name>`).
- Custom colors belong to the chat: everyone in a group can look up that group's colors, and a private chat's colors are visible only to that user. Each group or private chat can have up to 200 colors. Names can contain spaces if you quote them.
- The catalog and searches show 20 colors per page, and the reply includes commands you can copy to change pages.
- Color cards need `matplotlib` and `numpy`. Without them, you get text only.

See the [Color README (Chinese)](../../plugins/color/README.md) for input formats, data sources, and troubleshooting.

### `wolframalpha`: Wolfram|Alpha calculations

Ask Wolfram|Alpha questions about math, physics, chemistry, unit conversions, or public data. It replies in the same chat, and anyone can use it:

```text
/alpha 1+1
/wa sin(pi/4)
/alpha --mode=step integrate x^2
/alpha --mode=complete population of China
```

By default you get a short text answer. `--mode=step` returns the solution steps, and `--mode=complete` (or `--mode=cp`) returns the full result. A question can be up to 500 characters, and a reply is cut off at 2400 characters. Before you use it, an administrator has to set the App ID in `secrets.plugins.wolframalpha.appid`, and your questions are sent to Wolfram|Alpha's servers. See the [Wolfram|Alpha README (Chinese)](../../plugins/wolframalpha/README.md) for endpoints, timeouts, and troubleshooting.

### `guess_number`: Number-guessing sessions

Play a number-guessing game in a group or private chat. Choose a difficulty, then send a number:

```text
/guess
/guess easy
/guess hard
/guess hell
/guess status
/guess restart
```

Without a difficulty, the game starts at normal: a number from 1 to 100 and 7 tries. Easy is 1 to 50 with 10 tries, hard is 1 to 200 with 8 tries, and hell is 1 to 1000 with 10 tries. After each guess, the bot tells you whether it's too high or too low, how many tries you have left, and the new range. Use standard ASCII digits; a badly formatted guess doesn't use a try. Send `状态` to see your progress or `退出` to stop, and `/guess restart` starts a new game at normal difficulty. The game ends automatically after 3 minutes without a message. Each person can have one game at a time in each private chat or group, and you can't start one while another plugin is waiting for your reply. See the [Guess Number README (Chinese)](../../plugins/guess_number/README.md) for the input rules.

### `qingpet`: Group pets

Adopt a pet in your group, then feed it, keep it clean, and play with it every day. You can also train it, send it exploring, dress it up, and interact with other members. Every group's pets, users, items, economy, social activity, events, and trades are separate. Group administrators can change its settings, create events, and manage members who use the game.

Try these in a group first:

```text
/pet adopt Bean
/pet status
/pet feed apple
/pet explore forest
/pet shop
/pet visit @user
/pet task
/pet help
```

Your pet starts as an egg. Its status shows five attributes, its stage, experience, coins, outfit, and titles. Training, exploring, and visiting have cooldowns and daily limits, and the mini-games have cooldowns only. Repeating them too soon tells you how long to wait. If you have one pet, commands in private chat find its group automatically. If you have pets in several groups, put the group ID after the subcommand and before any other arguments.

Trading is off by default. To turn it on, a group administrator sends `/pet admin config 设置 trade_enabled true`. The `admin` commands work only in a group, for the group owner, group administrators, and Bot administrators. A group accepts at most 5 pet commands in 10 seconds, and commands beyond that get no reply.

> [!WARNING]
> `reset` resets a member's pet, while `delete` permanently deletes it. Neither can be undone automatically. Add `confirm` at the end to continue. Otherwise, the command only shows a warning.

Messages about falling pet stats, show results, and weekly activities go to the right group in `targeted` mode, so set up the target groups first. See the [QingPet README (Chinese)](../../plugins/qingpet/README.md) for all commands and aliases, cooldowns, prices, growth requirements, group settings, data locations, and the first-deployment check.

### `echo`: Echo and greeting example

To make sure XiaoQing receives messages and can reply, send `/echo hello`. She replies `hello`:

```text
/echo <text>
/回显 <text>
/hello
/你好
```

`/echo` repeats your text as is, up to 3000 characters, keeping newlines and tabs, and shows help when you give no text. `/hello` greets the sender. It works in groups and private chat.

The plugin has no configuration, credentials, data files, or scheduled tasks. To write the simplest possible plugin, start with the [Echo README (Chinese)](../../plugins/echo/README.md).

### `example_source`: Example source following the integration convention

This example lets you use private chat to ask XiaoQing to pass on a message. It follows the three steps in [Connecting a new source](03-plugin-development.md#connecting-a-new-source). It comes with the repository but isn't loaded by default (`enabled` is `false` in `plugin.json`).

```text
/relay send <user> <message>
/relay list
/带话 ...
```

- `send` saves your message, then offers it to the recipient's proactive material ledger. XiaoQing can bring it up in their private chat. If the ledger is off, the message is only saved. This command's `effect` is `send`, so an unattended scheduled task needs its owner's approval first.
- `list` lets the recipient read their messages. Its `effect` is `read`, so it can run without approval.
- The commands work only in private chat. Resetting the recipient's private chat also deletes messages left for them.

How to turn it on, where the data lives, and the tests are in the [Example Source README (Chinese)](../../plugins/example_source/README.md).

---

## Command entry index

This table comes from each plugin's `plugin.json` file. It lists every top-level command with its aliases, permissions, and where it works. A shortcut that leads straight to a subcommand is listed on the row of the command it belongs to. To see subcommands, arguments, and examples, send `/help <command>`.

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
| `bot_core` | `/link` | Public | Private |
| `bot_core` | `/unlink` | Public | Private |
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
| `pendo` | `/pendo`; shortcuts `/日程`, `/待办`, `/日记` (same as `/pendo event`, `/pendo todo`, `/pendo diary`) | Public | Private |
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
| `wechat_secretary` | `/wx` | The owner, who must be a Bot administrator | Private |
| `wolframalpha` | `/alpha`, `/wolfram`, `/wa`, `/计算` | Public | Private, Group |
| `xiaoai` | `/xiaoai`, `/小爱`, `/米家` | Bot administrator | Private |
| `xiaoqing_agent` | `/agent` | Public (`model` needs a Bot administrator; tools follow initiator permissions) | Private, Group |
| `xiaoqing_chat` | `/xc` | Public | Private, Group |
| `xiaoqing_chat` | `/channel` | Bot administrator | Private |
| `xiaoqing_companion` | `/companion`, `/主动` | Public (switching a group's ledger needs a group administrator) | Private, Group |
| `xiaoqing_life` | `/life` | Bot administrator | Private, Group |
| `xiaoqing_memory` | `/mem` | Bot administrator | Private |

---

## Scheduled-task index

Times usually use `config.timezone`, which defaults to `Asia/Shanghai`. Tasks can set their own timezone. For example, `xiaoqing_life` travel postcards use Beijing time.

“Delivery” tells you where results go:

| Delivery mode | Where the result goes |
|---|---|
| `broadcast` | Sends the same result to all the task's target groups |
| `targeted` | The plugin chooses a group or private chat for each message. Groups must be among the task's target groups, and private messages go to the person's primary account |
| `reply` | Returns to the chat the request came from. For a private chat, Core remembers who asked and on which channel, and sends nothing if that account has been unlinked since |
| `silent` | Runs the task without sending messages |

Both `broadcast` and `targeted` use the same target-group settings. Core uses the first one set in this order:

1. `plugins.<plugin>.schedules.<task ID>.group_ids` in your deployment configuration. An empty list means this task doesn't send messages to any group.
2. `group_ids` in the task entry.
3. `default_group_ids` of each channel.

For example, add this to `config/config.json` to send APOD to only one group:

```json
{
  "plugins": {
    "apod": {
      "schedules": {
        "apod_daily": {
          "group_ids": ["qq:123456789"]
        }
      }
    }
  }
}
```

Use the task ID from the table below in your configuration. See [Schedule fields](03-plugin-development.md#schedule-fields) for all delivery rules.

| Plugin | Task ID | Time | Delivery | Function |
|---|---|---|---|---|
| `ads_paper` | `ads_paper_offers` | Daily 09:00 | `silent` | Offer upcoming deadlines, new citations, and papers matching each person's research interests to their own ledger |
| `apod` | `apod_daily` | Daily 13:30 | `broadcast` | Send the daily astronomy picture |
| `arxiv_filter` | `check_10_00`, `check_10_30`, `check_11_00`, `check_11_30`, `check_afternoon` | Weekdays 10:00–19:30, every half hour | `broadcast` | Check that day's list and send recommendations. The first four tasks each run once, while `check_afternoon` runs every half hour from 12:00. |
| `arxiv_filter` | `final_check_12_00` | Weekdays 20:00 | `broadcast` | Make the last check of the day |
| `chime` | `chime_check` | Daily 09:00, 21:00 | `targeted` | Check for updates to the repeating-source catalog |
| `earthquake` | `poll` | Every 5 minutes | `targeted` | Send new earthquake reports of magnitude 4.0 or higher |
| `github` | `daily` | Daily 08:30 | `broadcast` | Send the daily Trending list |
| `github` | `github_offers` | Daily 09:30 | `silent` | Offer popular daily Trending repositories that match keywords to proactive material ledgers. It downloads the page only if `offer_scopes` is set. |
| `minecraft` | `check_log` | Every 5 seconds | `targeted` | Forward server log events |
| `pendo` | `pendo_reminders` | Every minute | `targeted` | Send event and task reminders |
| `pendo` | `pendo_daily_briefing` | Every minute | `targeted` | Send daily briefings at each user's local time |
| `pendo` | `pendo_diary_reminder` | Every minute | `targeted` | Send journal reminders at each user's local time |
| `pendo` | `pendo_migrate_todos` | Minute 05 every hour | `targeted` | After a user's local date changes, move unfinished planned tasks from yesterday forward, once per user each day |
| `pendo` | `pendo_prune_operation_logs` | Daily 00:15 | `silent` | Remove expired operation logs, undo snapshots and confirmed reminder history |
| `pendo` | `pendo_weekly_finance_summary` | Every minute | `targeted` | Send weekly financial summaries at 21:00 on Sunday, in each user's timezone |
| `pendo` | `pendo_month_end_finance_summary` | Every minute | `targeted` | Send monthly financial summaries at 21:00 on the last day of the month, in each user's timezone |
| `pendo` | `pendo_cleanup_demo_data` | Minute 15 every 6 hours | `silent` | Remove expired data from the web demo |
| `qingpet` | `qingpet_decay` | Every minute | `targeted` | Reduce pet stats over time |
| `qingpet` | `qingpet_daily_reset` | Daily 00:00 | `silent` | Reset daily pet activity |
| `qingpet` | `qingpet_trade_expiry` | Every 5 minutes | `silent` | Handle expired trade listings |
| `qingpet` | `qingpet_pet_show_settlement` | Every minute | `targeted` | Finish pet shows that have ended |
| `qingpet` | `qingpet_weekly_activity` | Monday 10:00 | `targeted` | Calculate weekly activity results |
| `qingssh` | `cleanup` | Every minute | `silent` | Disconnect SSH connections that have no active session |
| `signin` | `yingshi` | Daily 00:30 | `broadcast` | Sign in to Yingshijufeng each day |
| `twitter` | `twitter_fetch` | Daily 03:00 | `silent` | Find new images in the background |
| `wechat_secretary` | `wechat_secretary.inbox` | Every 3 seconds | `targeted` | Handle new WeChat messages and send drafts to the owner in private chat. This requires `enabled`. |
| `xiaoai` | `xiaoai_auth_health` | Every 30 minutes | `targeted` | Check and automatically renew Xiaomi Home and XiaoAi authorization. Send a private message if the user needs to log in again. |
| `xiaoqing_chat` | `xiaoqing_chat.daily_life` | Daily 05:30 | `silent` | Plan small events for XiaoQing's day based on her persona and routine |
| `xiaoqing_chat` | `xiaoqing_chat.life_memes` | Minutes 07 and 37 every hour | `silent` | Import memes from `xiaoqing_life` into the media library, when allowed by `life.enable_life_memes` |
| `xiaoqing_chat` | `xiaoqing_chat.memory_sync` | Minutes 13 and 43 every hour | `silent` | Send queued chat messages and memory updates. If the service is unavailable, continue when it returns. |
| `xiaoqing_chat` | `xiaoqing_chat.proactive` | Every 5 minutes | `targeted` | Start conversations in quiet groups as another member, and privately contact people whose ledger is on. `proactive.enabled` controls it, and the included behavior configuration turns it on. |
| `xiaoqing_chat` | `xiaoqing_chat.urgent_proactive` | Every minute | `targeted` | Check a chat right away when its ledger receives highly important or soon-due material, using the usual proactive message rules. If there's nothing new, do nothing. It uses its own task ID for target groups. If you set groups for `xiaoqing_chat.proactive`, set the same groups here too. |
| `xiaoqing_chat` | `xiaoqing_chat.life_followups` | Every 5 minutes | `reply` | When XiaoQing is awake and has finished a friend's video, return to that chat with a sentence or two. This is controlled by `life.enable_watch_requests`. |
| `xiaoqing_life` | `xiaoqing_life.tick` | Every 15 minutes | `silent` | Use her routine, limits, and interests to decide whether to browse, then browse in the background if needed. After checking, add new experiences to shared memory. This requires `enabled`, which is off by default. |
| `xiaoqing_life` | `xiaoqing_life.travel` | Hourly, Beijing time | `silent` | If there are no travel postcards for the day, ask Codex to draw them in the background, then save them. Both `enabled` and `travel_enabled` must be on. |
| `xiaoqing_memory` | `xiaoqing_memory.tick` | Every 30 minutes | `silent` | Save how often memories have been used. Organize scopes with new events in the background at night or when enough events have built up. Once each night, also update the page about XiaoQing, check its content, and clean up all scopes. Nothing is organized when `enabled` is off. |

Pendo checks for briefings, journal reminders, and financial summaries every minute, but sends them based on each user's timezone.

---

## Plugin data and backups

Each plugin keeps its data in `data/<plugin_name>/` by default. The plugin's own README lists the files. `data/` also holds Core's own data:

| File | What it holds |
|---|---|
| `identity.sqlite3` | Linked accounts and web logins |
| `user_schedules.json` | Scheduled tasks that users asked XiaoQing to set up |
| `scheduled_receipts/` | Scheduled messages that have been sent but not settled yet |
| `forget_pending.json` | Requests to forget a chat that aren't finished yet |

The simplest backup is to stop XiaoQing and copy all of `data/`, including hidden files. To back up while she is running, or to back up only part of the data, handle each kind as follows:

| Type | Examples | What to back up |
|---|---|---|
| SQLite | Pendo, QingPet, Core's `identity.sqlite3` | Use the SQLite backup API, then check the integrity of the copy |
| Atomic JSON, written in full before it replaces the old file | Chat, Smalltalk, CHIME, Earthquake | Each kind of data has a single file. Back it up directly. |
| Media cache | APOD images, web page previews, color samples, synthesized speech | You can skip these. Missing files are downloaded or created again when they're needed |
| Sessions and output | Codex, XiaoQing Agent | Back up indexes, conversations, archives, and task output together |
| Model files | arXiv Filter | The configuration, weights, and tokenizer in `plugins/arxiv_filter/best_model/`, which is outside `data/` |

Settings and secrets are in `config/`, so back that up too. Syncing the source code doesn't include your data or secrets.

> [!WARNING]
> While the bot is running, use the SQLite backup API for a consistent snapshot. Don't copy a database file that is being written.

---

## Plugin verification

After changing a plugin, run its own tests, then use the smoke script to check private and group commands in a temporary directory:

```bash
python -m pytest -q tests/plugins/<plugin_name>
python scripts/run_command_matrix.py
```

Related documents:

- [Plugin development](03-plugin-development.md)
- [Configuration](06-configuration.md)
- [Message flow](08-message-flow.md)
