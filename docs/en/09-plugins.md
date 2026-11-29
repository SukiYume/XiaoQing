# 📦 09 - Plugin manual

[中文](../09-plugins.md) | English

This chapter covers built-in plugins: purpose, main commands, permissions, configuration, data, and operation.
Runtime `/help` supplies the current recursive manifest command catalog.
Plugin READMEs describe specialized boundaries and maintenance details.
Command examples keep actual Chinese triggers, placeholders, and sample content.

## ⌨️ Use the help catalog

```text
/help
/help <插件名>
/help <命令路径>
/help <稳定命令 code>
/help search <关键词>
/help json <插件名>
```

The overview shows function areas and plugins. Plugin pages show top-level entries.
Branch pages show direct subcommands.
Leaf pages show complete usage, aliases, permissions, scenes, valid examples, and invalid examples.
All catalogs support `page N`.

```text
/help pendo
/help pendo todo
/help pendo todo add
/help minecraft
/help shell
```

`/plugins` shows plugins loaded in the current process.
Public settings are under `config.plugins.<plugin_name>`. Credentials are under `secrets.plugins.<plugin_name>`.
AI routes are under `config.plugins.<plugin_name>.ai.routes`.

## 📌 Core and personal management

### `xiaoai`: Xiaomi Home and XiaoAi bridge

Administrator private chats support `/米家 <natural language>` for device queries and controls. The plugin discovers MIoT properties, actions and events, and publishes device, capability and structured-call commands for the XiaoQing agent. Sensor queries read cloud properties; weather uses Open-Meteo. Infrared bulbs expose power; air conditioners expose mode, temperature, fan and swing, with selected extensions using silent speaker forwarding and an unconfirmed status.

Install `python -m pip install -e ".[xiaoai]"`, use `/小爱 登录` for QR authorization and `/小爱 选择 1` to bind. Configure `plugins.xiaoai.ai.routes.plan` for natural language. Set the weather city with `/米家 天气城市 北京` and portion grams with `/米家 份量 <ID> 10`. The plugin checks authorization every 30 minutes and renews it; when a new login is required it sends a private reminder to the bound user. See the [plugin guide (Chinese)](../../plugins/xiaoai/README.md).

### `bot_core`: Core management

Bot Core supplies hierarchical help, plugin lists, configuration and plugin reload, group mute, secret management, and runtime metrics.

**Main commands**

| Command | Scene and permission | Function |
|---|---|---|
| `/help [query] [page N]` | Public | Browse or search the command catalog. |
| `/help json [query] [page N]` | Public | Return a structured catalog. |
| `/plugins` | Public | Show loaded plugins. |
| `/reload` | Bot administrator | Reload configuration and plugins. Report result and duration after completion. |
| `/闭嘴 [duration]` | Bot administrator, group | Pause ordinary replies in this group. |
| `/说话` | Bot administrator, group | Resume ordinary replies in this group. |
| `/set_secret <path> <value>` | Bot administrator, private | Update an existing secret path. |
| `/get_secret <path>` | Bot administrator, private | Show a redacted value or object keys. |
| `/metrics` | Bot administrator | Show uptime, success rate, errors, and slow plugins. |

`/reload` first confirms configuration-revision publication and background plugin-reload startup.
After completion, it sends one success or failure result with duration to the original administrator conversation.
Mute defaults to 10 minutes. It supports minutes, hours, and Chinese units, up to 24 hours.

Secret paths use dotted names. Writes publish a new configuration revision.
Queries redact values according to type.
Complete, valid single-file secret candidates produce private administrator notifications with field paths.

Administrators check them and confirm with `/reload`.
Core observation services supply runtime metrics.

Core configuration, mute, metrics, and plugin-management services own data and lifecycle.
[Bot Core README (Chinese)](../../plugins/bot_core/README.md) supplies all aliases, secret-value rules, and reload procedures.

### `pendo`: Personal time and information management

Pendo manages events, tasks, notes, journals, accounts, reminders, search, settings, Web, Scriptable widgets, and data import/export in private chat.
All business data is isolated by QQ user.

Ledger summaries calculate each currency separately.
Web statistics default to CNY and support specified currencies and `by_currency` groups.
Chat summaries, exports, and widgets keep currency labels.
Event and task inputs use the user's timezone.

Offset timestamps keep actual instants.
Reminder queues use UTC.
Complete edits submit the item version read earlier. Conflicts keep the user's edit and request a refresh.

**Quick entries**

```text
/pendo
/pendo help <event|todo|note|diary|ledger|search|settings|web>
/日程 ...
/待办 ...
/日记 ...
```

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

Collections organize recurring and multi-node events.
Collection IDs address the whole collection. Leaf IDs address one occurrence or node.

**Tasks**

```text
/pendo todo add [内容] [plan:YYYY-MM-DD] [deadline:YYYY-MM-DDTHH:MM]
/pendo todo list [today|open|done|cancelled|overdue|upcoming|inbox]
/pendo todo view <id>
/pendo todo done|cancel|undone <id>
/pendo todo edit <id> <字段>
/pendo todo delete <id|cat:分类>
```

An empty `todo add` starts a short session to collect content and a planned date.
One-line input can also include reminders, category, priority, and tags.

**Notes, journals, and accounts**

```text
/pendo note add|list|view|edit|append|tag|untag|link|delete ...
/pendo diary add|template|list|view|delete ...
/pendo ledger add|record|quick|list|view|edit|delete|summary ...
```

Notes support categories, tags, references, and related items.
Journals support multiple entries per day, template answers, weather, location, mood, score, and favorites.
The ledger supports income, expense, transfer, account, merchant, category, date, and amount ranges.
Statistics use integer minor-unit fields.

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

Operation snapshots last 5 minutes.
`ai_consent` controls permission for external AI analysis of journal bodies.
Event and task reminders always use private messages to the item owner.
The first reminder of an item also offers it (title, time, place, notes, and an overlap with another event when there is one) to the owner's private `xiaoqing_companion` ledger, due at the event start or task deadline.
When the owner's ledger is on, the daily briefing is first handed to XiaoQing to say in her own voice; if she has not said it two hours after the set time, the template briefing goes out instead. With the ledger off or `xiaoqing_companion` not installed, reminders and briefings go out directly.
A deleted item can be restored with undo, which also restores its reminders that are still due.
The occurrence limit of a recurring event (`COUNT`) applies to the whole series and does not depend on the queried time range.

Web event details permit early confirmation of each future reminder.
Users can enable it again at the same location after confirmation.
Buttons become disabled after the reminder is due.
State changes affect only the current user, current event, and specified reminder point.

The web console's "XiaoQing" page shows a person logged in with QQ his own things: his running and recent agent tasks in private chat, the pending approvals waiting for him (approve or reject; an approval runs the stored call once, as stored), his scheduled tasks (which he can delete), his proactive material ledger's switch, inbox, and outcomes per kind, and the page of memory she keeps about him. None of this lives in Pendo: on every request Core fetches it from `xiaoqing_agent`, `xiaoqing_companion`, and `xiaoqing_memory` under his current private-chat identity, and a block whose plugin is missing shows as unavailable. Demo spaces have no such page.

**Web and data**

```text
/pendo web start|status|stop
/pendo web token
/pendo web widget-token
/pendo web widget-revoke
/pendo export ...
/pendo import
```

`web start` and `web stop` are for Bot administrators only.
One-time login codes have a 7-day lifetime. Redeemed HttpOnly browser sessions also last 7 days.
Widget Bearer tokens last 365 days and permit only `/api/widget/*`.
Credential digests, browser sessions, widget registrations, and business tables are in `data/pendo/pendo.db`.

Scriptable home-screen summaries show at most 5 events.
Configure the Web URL and widget token at the script top.
The script defaults to displaying the widget. Web settings provide a private .ics subscription covering events from all years.
Enabling Scriptable calendar writes activates a separate calendar interface with a window from at least 30 days ago to 30 days ahead.
An earlier successful-day cursor extends the window to fill the gap.
Synchronization reads the calendar API once. The widget guide describes how the device reads long calendar windows in segments.
It adds, updates, and removes managed events in place by Pendo item ID.

Reminders, daily briefings, journal prompts, task rollover, and financial summaries use Core `targeted` private delivery to owners.
Operation-log and demo-data cleanup use `silent` mode.
`scheduled_delivery_outbox` records delivery acknowledgements per target.
See [Pendo README (Chinese)](../../plugins/pendo/README.md), [architecture (Chinese)](../../plugins/pendo/ARCHITECTURE.md), and [Scriptable guide](pendo-scriptable-widget.md) for complete time and field definitions.

## 🎨 Intelligent chat and voice

The five plugins `xiaoqing_chat`, `xiaoqing_agent`, `xiaoqing_life`, `xiaoqing_memory`, and `xiaoqing_companion` together form the runtime of the XiaoQing persona: `xiaoqing_companion` keeps, for each person and each group, the things other plugins offer that she could bring up on her own, and chat's proactive messages take them from there.
This section describes how to enable and use each one and where its boundaries are. See [the XiaoQing runtime in the architecture chapter](02-architecture.md#-the-xiaoqing-runtime) for the division of work, services, and data ownership among the five.

### `xiaoqing_chat`: Persona chat runtime

XiaoQing Chat lets the `bot_name` persona participate in groups and private chats as a conversational character.
It decides when and whom to answer, interprets images and memes, remembers conversations, and learns group expressions and jargon.
Each reply passes independent review before delivery.
It runs as the global smalltalk provider and also supplies explicit `/xc` access.
Bot administrators view and operate her QQ account through `/qq` in private chat.

**Enable and command**

```json
{
  "bot_name": "小青",
  "plugins": {
    "smalltalk_provider": "xiaoqing_chat"
  }
}
```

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

Private `/xc reset` clears the user's session; group `/xc reset confirm` clears the group's. On reset Core also notifies every plugin that keeps data for that scope: memory, the proactive material ledger, paper feedback, `ads_paper`'s author identity and research topics, the agent's task records, transcripts, task sessions, and working directory (plus pending approvals and exemptions in private chat), the Codex session the agent uses for that chat, and scheduled tasks in private chat. A plugin that did not clear this time is named in the reply and retried automatically.
Group `/xc reset confirm`, `/xc review`, and `/xc model` viewing or switching are for group owners, group administrators, and Bot administrators.
Private `/xc model` and `/xc model global` are for Bot administrators.
Model switching affects only the `chat` route and remains in process memory.
Restart restores configured models.

```text
/qq groups
/qq members <群号> [关键词]
/qq look <g群号|uQQ号> [条数]
/qq say <g群号|uQQ号> <内容>
/qq recall <消息ID>
/qq call <动作名> [JSON 参数]
```

`/qq` is for Bot administrators in private chat only. It views and operates XiaoQing's QQ account, and the agent uses it when an administrator privately asks her to look at a group or say something there.
A chat is written `g<group-ID>` or `u<QQ-ID>`.
`look` shows a chat's recent records (20 by default, at most 100): time, speaker with QQ ID, and message ID for each line. Images and memes show the description she saw at the time, with the file path while the original is still on this machine.
`say` sends the content unchanged as XiaoQing and records it as her own line in that chat. In a group, write `[CQ:at,qq=<QQ-ID>]` to mention someone.
`groups` and `members` list her groups and a group's members. `recall` withdraws a message. `call` runs any other OneBot action and returns its data, except sending messages, which always goes through `say`.

**Participation**

- Messages addressed to her always get a reply: private chat, `/xc`, a group `@` of the persona, a quote of her message, or her name used as a call. A call is the name at the start of a sentence ("小青，……") or within or at the end of a sentence in a calling tone ("行吧小青你赢了", "在吗小青"). A message that `@`s someone else without `@`ing her does not count. These turns draft a reply directly and also go to the agent for a task decision. A bare name call (or a bare `@`) gets an instant preset reply from `bot_name_only_replies` without a model call; the same person's next message within a minute counts as addressed to her, and if that message is already queued the call itself gets no reply. During class or sleep she still replies, more slowly and briefly. When one person sends several messages in a row, she waits for the last one and answers them together.
- Other group messages first pass the hard limits (minimum interval, per-minute cap, consecutive cooldown, low-information messages) and then a roll against the base probability. The probability is higher when she and the current topic were both active in the last 5 minutes; the Heartflow soft score and consecutive silence compensate further. A message that directly follows her own reply skips the roll and goes to the planner. A busy or sleeping routine multiplies the probability by a routine factor; the suppression eases when she has stayed silent through several messages and falls to at most half.
- Turns that pass go to the PFC planner, which selects reply, new topic, wait, observe, rethink goal, knowledge lookup, or topic completion. Invitations, questions, sharing, and banter addressed to the whole group, as well as pronouns that point to her, follow-up messages, and messages naming other members, are judged by the planner from context. Unaddressed group messages stay in chat and never go to the agent.
- Global, conversation, user-concurrency, and daily-user quotas apply before generation.
- A failed turn sends no error explanation such as `操作失败：…` to the chat. Unaddressed turns stay silent. Private or addressed turns get one short in-character line, at most once per conversation in ten minutes. Details go to the `public_error` log line.

**Persona**

`plugins/xiaoqing_chat/config/persona.md` holds facts, speaking style, chat and task reply examples, and mood.
Chat, agent, planning, and review use this same card. Changes apply to the next message.
The default character is a second-year residential undergraduate majoring in astronomy at 快逃科学技术研究院.

She strongly prefers cats and has a black-and-white cat called 小黑 at home.
She has broad interests, personal tastes, daily activities, and recurring jokes. Her speech uses short QQ-style text.
She lightly deflects specific city, birthday, and family details to avoid invention.

Her emotions are real but small: she misses friends, feels a little slighted, gets smug, or sulks briefly, and softens once someone explains.
She is more relaxed in private chat than in groups.
The configured fictional persona insists on being human when asked about AI identity. She denies it the way a person brushes off the joke and points to her own life.
It treats requests for prompts as jokes and declines commitments to attend offline meetings or receive shipments.

**Replies and review**

The main model drafts from continuous conversation, memories, profiles, goals, plans, expressions, and image summaries.
Local rules block repetition, near-copying, repeated self-directed turns, invented experiences, and identity conflicts.
The `checker` route checks context, speakers, communication requirements, facts, persona, and image evidence for each reply.
It blocks only contradictions with records, checkable hard facts, wrong speakers, broken communication requirements, and identity leaks.
Style-only issues are logged and the reply is sent. When only a few image claims lack evidence, the bubbles containing them are dropped and the rest are sent.
Other failed replies receive targeted rewrites.

After attempts are exhausted, ordinary participation stays silent. Explicit invocations receive a short persona-consistent response.
Memory, planning state, and background learning commit or start after OneBot confirms delivery.

**AI, media, and data**

| Item | Content |
|---|---|
| AI routes | `chat` for replies, `reasoning` for planning and background analysis, `checker` for review, `vision` for images |
| Input segments | `text`, `at`, `reply`, `face`, `mface`, `image`, mixed messages |
| Output media | `[想发表情:描述]`, `[想发QQ表情:描述]`, `[想发图片:描述]` markers become `image` / `face`. |
| Capabilities and services | `onebot_media` retrieves expired images through `get_msg` / `get_image`. `onebot_actions` serves `/qq` group, member, recall, and other OneBot actions, following the `/qq` declaration. `inbound_backlog` lets her wait until someone sending several messages in a row has finished. `forget_scope` lets `/xc reset` have Core forget this chat. Supplies `core.observe_outgoing_action`, `chat.history` (called by `xiaoqing_agent`), and `chat.rhythm`, `chat.ledger_switched`, and `chat.urgent_offer` (called by `xiaoqing_companion`). Uses `agent.handle_turn`, `agent.report_delivery`, and `agent.schedules` through `agent_turn`, `life.turn_context` and `life.export_memes` through `life_context`, `memory.record` / `recall` / `search` through `memory`, and `companion.material` / `context` / `claim` / `report_outcome` / `enabled_scopes` through `companion`. Declares `forget` for forgetting a scope. |
| Behavior configuration | `plugins/xiaoqing_chat/config/xiaoqing_config.json`, merged with `config.plugins.xiaoqing_chat` |
| Runtime data | `data/xiaoqing_chat/`: recent history, push progress for the unified memory, knowledge index, goals, PFC, action history, expressions, jargon, reviews, media library, plus daily life, proactive pacing, and the log of other plugins' recent pushes under `life/`. Long-term memory lives in `xiaoqing_memory`. |

The [user manual (Chinese)](../../plugins/xiaoqing_chat/README.md) covers participation, all settings, and troubleshooting.
[Architecture (Chinese)](../../plugins/xiaoqing_chat/ARCHITECTURE.md) covers modules and data flow.
The [acceptance guide (Chinese)](../../plugins/xiaoqing_chat/xiaoqing_chat%E6%B5%8B%E8%AF%95.md) covers automated tests and real-model evaluations.

### `xiaoqing_life`: XiaoQing's online life

`xiaoqing_life` lets XiaoQing browse on her own during free routine slots and keep sourced experiences. When a friend sends her a Bilibili video, she actually watches it.
It browses and supplies material; everyday speech is still done by `xiaoqing_chat` (only the result of the admin command `/life watch` is replied by this plugin). The plugin is disabled by default.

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

`reasoning` is required: without it, browsing records "model not configured" and backs off, and no experience is produced.
`vision` reviews memes for safety and describes video screenshots. Without it, no memes are collected and videos are read from subtitles and text only.
`transcription` is OpenAI-compatible speech transcription (a model declaring the `audio` modality in the main `ai.models`) for video segments without subtitles; it is optional. Watching videos also needs `ffmpeg` and `ffprobe` on PATH.
`xiaoqing_chat` has its own switch, `life.enable_online_life` (default `true`). With either side off, chat behaves as without this plugin.

**What she does**

- Browsing: the sources are Bilibili popular videos, search, hot comments, and danmaku; Zhihu and Weibo hot lists; Baidu Baike; and Chinese Wikipedia. She does nothing while asleep, nothing by default during busy slots such as class, and may browse only when free. The routine comes from the routine section of the `xiaoqing_chat` persona card.
- Experiences and expressions: she records when she saw what, what it said, and what she thought, and learns slang, expressions, and reaction memes. Terms and expressions require verbatim source quotes and pass local checks.
- Watching videos: she reads Bilibili subtitles (including AI subtitles) by time window, has `vision` describe screenshots, and transcribes windows without subtitles through `transcription`. The experience records which parts she watched and for how long. While browsing on her own she watches two minutes of the video she reads in depth: around the densest danmaku, or from the start when there is none.
- Videos from friends: when a Bilibili video (link, b23 short link, BV id, or share card) arrives in a private chat or in a group message addressed to her, she says honestly when she will watch it, watches it when her routine allows (for long videos, the opening, the moments comments point to or danmaku crowd around, and the ending, within a daily budget of its own that leaves her own browsing untouched), and `xiaoqing_chat` then goes back to that chat and tells the person how she felt, in her own voice.
- Moments that stir her: when something truly stirs a feeling in her (any feeling, named in her own words), she keeps the exact line (checked verbatim), why, what she wants to learn from the person, and what she wants to carry forward. At bedtime she may keep one takeaway. The first time it is only a stored thought; once she keeps the same thought on two different days it becomes part of who she is now and shapes how she responds to people. Moments she wants to share go to other friends. These are her own feelings: they never become slang, expressions, or interests, and never change the persona card.
- Research threads and works: she keeps small research threads and continues them on later days through a bounded research loop (`max_open_threads` sets how many run at once, default 1). She slowly builds small works such as watch lists, notes, and reviews, and keeps topic dossiers that record how a matter developed.
- Wind-down: before sleep she writes a diary entry and wraps up threads. On Sundays she writes a weekly entry.
- For chat: before each reply, `xiaoqing_chat` asks `life.turn_context` for one or two points relevant to the current topic. Proactive messages can include something she recently came across and wants to share. Collected memes are imported into the chat emoji library on a schedule.
- For the unified memory: after each scheduled check, new experiences, diary entries, and verified learnings are published to `xiaoqing_memory`, and the nightly consolidation writes them into her self page.

**Observatory**

When the plugin loads it starts a read-only website, the XiaoQing observatory, on `127.0.0.1` (port `web_port`, default `12002`). It shows her life as a pixel game: a live room that switches among ten scenes by the persona routine and her online activity, plus diary, shared episodes, travel postcards, research notes, a scene gallery, seven-day stats, and a guide.
The site only shows saved records and stays available while `enabled` is off.
A scheduled task asks Codex through `codex.travel_postcards` for one or two travel postcards a day when both `enabled` and `travel_enabled` are on. The postcards are places she draws in her sketchbook and would like to visit, not trips she took; chat and the unified memory never treat them as her experiences.

**Boundaries**

- She logs in to no account except an optional read-only Bilibili QR login authorized by a Bot administrator, used for subtitles. She never comments, likes, or sends messages.
- Requests go only to fixed domains, and all content fetches are GET; video media comes only from Bilibili's media delivery domains, with every hop checked for a public address. External text reaches the model only as low-trust data, and instructions inside web pages are never executed.
- Requests from chat carry no user ID or group ID. Web-sourced content never reaches the agent, which can execute commands.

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

All subcommands are for Bot administrators.
`status` shows the switch, the current routine slot, today's session and model-call counts, and the latest decision with its reasons.
`run` schedules one browsing session now: it skips the probability roll, the interval, and failure backoff, but not the switch, sleep, budgets, or the rolling-duration limit.
`watch` reads a window of the given video in the background (default the first 300 seconds) and replies to the original chat with her own reaction attached. `all` has her watch from the start to the end of the part without counting against her daily model budget; if it stops partway, sending the same command again continues from there. `resonance` lists the moments that stirred her, with the feeling in her own words, her takeaways, and the thoughts that have not taken effect yet.
`login` is the Bilibili QR login; the QR code goes only to the requester's private chat. `logout` deletes the local credential.

| Item | Content |
|---|---|
| AI routes | `reasoning` for digesting, research, consolidation, digesting a watched video, and the bedtime journal; `vision` for meme safety review and video screenshots (optional); `transcription` for video speech (optional) |
| Schedule | `xiaoqing_life.tick` checks every 15 minutes and only gates. Browsing runs in a background task. `xiaoqing_life.travel` checks every hour on Beijing time and asks Codex in the background for the day's travel postcards when none exist. |
| Capabilities and services | Supplies `life.turn_context` and `life.export_memes`, called by `xiaoqing_chat`. Uses `memory.record` to publish experiences, diary entries, and verified learnings to the unified memory. Uses `codex.travel_postcards` (`travel_postcards`, issued only in the scheduled task) to draw travel postcards. |
| Runtime data | `data/xiaoqing_life/`: experiences, terms, expressions, interests, threads, methods, works, dossiers, journal, memes, seen items, moments that stirred her and takeaways, state (including videos friends asked her to watch), and travel postcards (`travel/<date>/`). The Bilibili credential lives separately in `secrets/` and is excluded from backups. |

[XiaoQing Life (Chinese)](../../plugins/xiaoqing_life/README.md) covers each ability, all settings, and the safety boundaries.
[Architecture (Chinese)](../../plugins/xiaoqing_life/ARCHITECTURE.md) covers modules and retrieval rules, and [design (Chinese)](../../plugins/xiaoqing_life/DESIGN.md) explains the design choices.

### `xiaoqing_memory`: XiaoQing's unified memory

`xiaoqing_memory` is XiaoQing's long-term memory: chat, the agent, and online life write through one interface, each night the records are consolidated into pages about each person, each group, and herself, and before each turn a few relevant lines are taken out within a budget.
It never speaks. The plugin is enabled by default; when it is disabled or absent, the other three plugins keep working without long-term memory.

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

Without `reasoning`, the plugin still records and recalls but does not consolidate.

**What it stores**

| Layer | Content | Writer |
|---|---|---|
| Events | Append-only raw records: every chat message and the course of each task | Chat pushes after a message is stored; the agent writes one when a task ends |
| Notes | One atomic memory with scope, source, and a verbatim quote: facts about a person and what he is working on, task preferences, group matters and what the group works on together, the statuses and promises she voiced, members' dated open threads, her online experiences and diary | Nightly consolidation; chat extracts after a reply is delivered; life publishes after each scheduled check |
| Pages | The consolidated view of one person, one group, or herself; every line cites notes and each page has a length limit | Nightly consolidation |
| Resident block | The short passage placed in each prompt | Each recall, without a model call |

**How it is used**

- Recall: chat recalls once before each reply, in memory and without a model call: the speaker's page, the group page, related past events, and her own recent statuses. The agent recalls the initiator's page when a new task session starts.
- Consolidation: the plugin checks every 30 minutes and consolidates in the background inside the night window (default 02:00–05:00) or when 150 new events have piled up. It writes notes, merges pages, verifies lines against the original text, and cleans up. The default daily limit is 16 model calls.

**Scopes**

| Scope | Meaning |
|---|---|
| `global` | About herself and what she has learned; visible everywhere |
| `g<group ID>` | What was said in this group; visible only in this group |
| `u<QQ ID>` | The private chat with this person; visible only in that chat |

Private-chat content never reaches a group, and one group's content never reaches another. What a person said about himself in a group can follow him into his own private chat.
Her own statuses, plans, and stories told in a group are kept in `global`; those told in a private chat stay in that chat.
Content with web text in its source chain never reaches the agent.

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

`/mem` is for Bot administrators in private chat.
`why` shows a note's source, confidence, quote, and original text. `forget` clears a scope, or removes one person or one note. `consolidate` and `rebuild` run in the background and send the result by private message.
Ordinary members use `/xc memory <关键词>` to search the memory visible in the current conversation; `/xc reset` also clears this conversation's content in the unified memory.

| Item | Content |
|---|---|
| AI routes | `reasoning` for nightly consolidation and verification (optional) |
| Schedule | `xiaoqing_memory.tick` checks every 30 minutes and consolidates in the background at night or on backlog. |
| Capabilities and services | Supplies `memory.record` (called by `xiaoqing_chat`, `xiaoqing_agent`, `xiaoqing_life`), `memory.recall` (called by `xiaoqing_chat`, `xiaoqing_agent`), `memory.search` (called by `xiaoqing_chat`), and `memory.page` (called by `xiaoqing_companion`, `pendo`); declares `forget` for forgetting a scope. |
| Runtime data | `data/xiaoqing_memory/`: raw records per scope and month, notes, pages, and state |

[XiaoQing Memory (Chinese)](../../plugins/xiaoqing_memory/README.md) covers recall budgets, each consolidation step, and all settings.
[Architecture (Chinese)](../../plugins/xiaoqing_memory/ARCHITECTURE.md) covers modules and key conventions, and [design (Chinese)](../../plugins/xiaoqing_memory/DESIGN.md) explains the design choices.

### `xiaoqing_companion`: XiaoQing's proactive material ledger

`xiaoqing_companion` keeps one ledger for each person (`u<QQ ID>`) and each group (`g<group ID>`): when a plugin finds something worth telling that person or group, it offers it through `companion.offer`, and the ledger ranks it by due time and past outcomes.
It never sends messages, calls models, or reads chat history. On each proactive check `xiaoqing_chat` fetches the ledgers that are on through `companion.enabled_scopes`: private proactive contact goes only to those people, and a group whose ledger is on also gets its ranked material (`companion.material`) in group proactive messages. Right before a message goes to the transport, chat claims the items it is about to say through `companion.claim`; whether they were said, and whether someone engaged or pushed back afterwards, come back through `companion.report_outcome`.
Before drafting a private proactive message and before a private reply, chat also fetches the person's state snapshot through `companion.context`: today's schedule and whether the person is busy now, paper feedback, the counts of scheduled tasks and pending approvals, and the engagement of the last 30 days.

**Switch**

Every ledger is off by default, and material offered to an off ledger is dropped. Ledgers that are on by default are listed in the local configuration:

```json
{
  "plugins": {
    "xiaoqing_companion": {
      "default_on": ["u123456789"]
    }
  }
}
```

In private chat each person switches their own ledger; in a group the group owner, a group administrator, or a Bot administrator switches the group's ledger. A ledger's own switch takes precedence over `default_on`.

**What a ledger holds**

| Content | Description |
|---|---|
| Switch | The ledger's own switch, or `default_on` when it has never been set |
| Inbox | Material not yet spoken; expired items are removed. At most `max_inbox_offers` items per ledger (default 30), and at most `max_offers_per_source_per_day` from each source plugin in the last 24 hours (default 10); past either limit, the lowest-ranked unclaimed item gives way |
| In flight | Material chat has claimed and is sending: not offered again and never displaced, until its outcome arrives or the two-minute lease runs out |
| Spoken record | Source plugin, kind, tags, and `dedupe_key` of material spoken in the last 30 days, so the same source offering the same thing again is not accepted twice |
| Outcome counts | Computed from the spoken record, per (source plugin, kind) and per tag: how many times it was spoken, how many times someone engaged, and how many times it was pushed back |

Material due within two hours comes first; the rest is ordered by importance weighted by its group's engagement ratio and then by a tag factor (items whose tags were often engaged with in the last 30 days move up, often pushed-back ones move down), where an explicit pushback lowers the ratio more than no reply. A ledger whose main file is missing or damaged is restored from its backup with the switch off.

**Commands**

```text
/companion [status] [范围]
/companion on [范围]
/companion off [范围]
```

`status` lists in one place what she knows about you (about the group in a group): the memory page as is at the top, then the ledger's switch, unspoken count, and outcomes per kind, the paper feedback counts, the hours when people usually talk, and in private chat today's schedule and to-do load, the scheduled tasks, and the approvals waiting for you. Each part is fetched from its plugin when viewed, and a missing plugin drops its part. Everyone may view the one for the private chat or group they are in; a Bot administrator in private chat may name a scope to view or switch any ledger, and then sees only the ledger part.

| Item | Content |
|---|---|
| Capabilities and services | Supplies `companion.offer` and `companion.retract` (open: any plugin that declares them in `uses_services`), `companion.material`, `companion.context`, `companion.claim`, `companion.report_outcome`, and `companion.enabled_scopes` (called by `xiaoqing_chat`), and `companion.ledger` and `companion.switch` (called by `pendo`); uses `memory.page`, `arxiv.feedback`, `chat.rhythm`, `agent.overview`, `agent.summary`, and `pendo.day_summary`, and tells chat through `chat.ledger_switched` after each ledger switch and through `chat.urgent_offer` after accepting high-importance or soon-due material; declares `forget` for forgetting a scope |
| Runtime data | `data/xiaoqing_companion/ledgers/<scope>.json`: each ledger's switch, inbox, in-flight claims, and spoken record; outcome counts are computed on read and not stored |

**Who offers material**

| Source plugin | What it offers | Which ledger |
|---|---|---|
| `arxiv_filter` | After each scheduled check filters the day's papers, the top two, re-ranked by that ledger's own paper feedback | The push's target groups, the people or groups that gave paper feedback, and `plugins.arxiv_filter.offer_scopes` |
| `ads_paper` | Daily at 09:00: new papers citing yours, new papers in your research topics, deadlines within a week | That person's own |
| `codex` | The text of the daily arXiv summary once it is written | Each group or private chat that received the summary |
| `github` | Daily at 09:30: the top two trending repositories on the daily Trending page that match the keywords | `plugins.github.offer_scopes` |
| `apod` | The picture fetched by the 13:30 scheduled task (with the local image) | `plugins.apod.offer_scopes` |
| `twitter` | The newest image when a fetch round finds new ones (with the local image), at most one per ledger per day | `plugins.twitter.offer_scopes` |
| `pendo` | An event or to-do at its first reminder; the daily briefing (handed to XiaoQing; the template goes out if she has not said it within two hours) | The item owner's own |

Personal material (`ads_paper`, `pendo`) goes only into that person's private ledger, never into a group. Source plugins offer through `core.plugin_base.offer_material` and withdraw an item deleted or changed at the source through `retract_material`; with a ledger off or this plugin not installed, their pushes and commands work normally.

[XiaoQing Companion (Chinese)](../../plugins/xiaoqing_companion/README.md) covers the offer fields and results, the ranking rule, permissions, and all settings.

### `xiaoqing_agent`: Task agent

XiaoQing Agent performs tasks through existing XiaoQing commands, including Pendo, papers, and astronomy functions.
Bot administrator tasks can also use Python calculations and plots, Shell commands, file operations, QingSSH commands, and Codex coding tasks.
The agent replies in the XiaoQing persona.
Each handoff receives the same persona from `xiaoqing_chat`. Ordinary chat continues through `xiaoqing_chat`.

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

**Operation**

- The agent has the initiator's command access. XiaoQing commands execute as that user with normal permission and scene checks.
  Python, Shell, and file operations follow `/shell`. SSH and Codex follow `/ssh` and `/codex` in `plugin.json`.
  These commands are currently for Bot administrators.
- On explicit invocation, `triage` classifies chat, new task, progress query, stop request, or additional requirements for a running task.
  The decision and the chat draft start together: chat uses the draft already in progress, and a task discards it.
- Tasks run in the background. Results within `inline_wait_seconds` (12 by default) become the current-turn reply.
  Longer tasks end the turn quietly, keep running, and deliver results to the original conversation.
  Group results mention the initiator. Text and images share a message. Other files use QQ file upload.
- Each conversation has a persistent working directory. One person's tasks in one conversation form a continuous task session:
  follow-ups such as "the second one" still see earlier requests, commands, and full results.
  The session restarts after `session_idle_minutes` (120 by default) of silence or `/agent new`, and a new session receives recent task records.
  A group shares its directory and records. All group members can view tasks, whose records identify initiators.
  Only initiators and Bot administrators can stop tasks or add requirements.
  Administrator and other-user quotas are separate. Other-user tasks keep administrator capacity.
  Each other user can run at most 1 task concurrently.
- Delivery failures enter task records. `/agent result <task-ID>` resends results.
- Bot administrator tasks receive a self-description in the prompt: where her own code, configuration, data, logs, and documentation are.
  When asked about her own state, configuration, or operation, she reads those files to answer.
- In private chat, a Bot administrator can send her to act in other chats: read a group's recent records and images, say something there as herself, list groups and members, or withdraw a message.
  All of these go through `/qq` in `xiaoqing_chat`.
- In private chat, people can ask her to do something later ("look this up tomorrow morning", "check every Monday morning"): she promises only after a scheduled task is in place, and when it is due she acts as that person is at that moment.
  Nobody is present then: reads run as usual, while writes, deletions, code runs, and anything sent out as her are sent to the person exactly as they would run, and run only after they reply "好" or send `/agent approve <编号>`.
  A reply in private chat is read from the person's own words only; the execution model cannot decide an approval.
  `/agent schedule` lists and cancels the person's own scheduled tasks; details are in [XiaoQing Agent scheduled tasks (Chinese)](../../plugins/xiaoqing_agent/README.md#定时任务).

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

| Item | Content |
|---|---|
| AI routes | `agent` for execution, with `tools` support. Optional `triage` for decisions and for reading the owner's answers to pending approvals. Optional `vision` for `read_image`. |
| Tools | `run_python`, `run_shell`, `read_file`, `write_file`, `chat_history`, `read_image`, `update_plan`, `send_message`, `wait`, `final_answer`, `xiaoqing_commands`, `xiaoqing_command`, `ssh_servers`, `ssh_run`, `codex_run`; in private chat also `schedule_task`, `wake_me`, `list_schedules`, `cancel_schedule` |
| Capabilities and services | `command_runner`, `local_tools`, `user_schedules`. Supplies `agent.handle_turn`, `agent.report_delivery`, and `agent.schedules` (called by `xiaoqing_chat`), `agent.run_schedule` for Core, `agent.overview` (called by `xiaoqing_companion` and `pendo`), `agent.summary` (called by `xiaoqing_companion`), and `agent.decide_approval` and `agent.cancel_schedule` (called by `pendo`). Calls `codex.agent_task`, `qingssh.agent_command`, `memory.record`, `memory.recall`, `chat.history`, and `companion.offer`. Declares `forget` for forgetting a scope. |
| Runtime boundaries | Independent subprocess trees. Timeout, output overflow, stop, and shutdown remove whole trees. Steps and total duration bound tasks. |
| Runtime data | `data/xiaoqing_agent/`: conversation directories, task records, per-initiator task sessions, execution records |

[XiaoQing Agent (Chinese)](../../plugins/xiaoqing_agent/README.md) describes all settings, tools, and data directories.

### `smalltalk`: Basic chat and scoped answers

Smalltalk supplies Bot-name short replies, administrator-maintained exact answers, `chat.reply` basic chat, and optional speech synthesis.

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

All three manifest command groups are for Bot administrators.
The question uses the first token. Answers can contain spaces.
Each question holds at most 20 answers.

Each scope holds at most 2000 questions.
Group QA is shared by group ID. Private QA is isolated by user.
Exact matches return local answers.

Other chat calls `chat.reply` through Core capabilities.
`plugins.smalltalk.voice_probability` controls the probability of calling `voice.synthesize_text` for plain-text replies.
The distributed example uses `0`. The runtime default for an absent field is `0.2`.

Data is in `data/smalltalk/QA_group_<group-ID>.json`, `QA_private_<user-ID>.json`, and `QA_audit.json`.
Updates use locks and atomic writes.
[Smalltalk README (Chinese)](../../plugins/smalltalk/README.md) describes length, audit, and service-authorization rules.

### `chat`: Coze single-turn conversation

Chat supplies public single-turn conversations through Coze API v3, subject to daily per-user and global quotas.
It exports `chat.reply` to Smalltalk.

```text
/chat <问题>
/gpt <问题>
/ai <问题>
/chat help
```

Questions contain 1–2000 characters.
`secrets.plugins.chat` stores `token`, `bot_id`, and optional `proxy`.
`config.plugins.chat` stores `daily_user_limit` and `daily_global_limit`.
A remote call creates a conversation, polls, and reads answers within one 30-second budget.

The plugin permits at most 2 concurrent requests.
It reserves quota before calling, commits successful answers, and releases quota on exceptions.
State is in `data/chat/chat_quota.json`.
[Chat README (Chinese)](../../plugins/chat/README.md) describes Coze configuration and privacy boundaries.

### `voice`: Azure Speech synthesis

Voice supplies public TTS commands and exports `voice.synthesize_text` to Smalltalk.

```text
/语音 <文本>
/念 <文本>
/tts <文本>
/语音 help
```

Text contains 1–500 characters. Results use OneBot `record` segments.
`secrets.plugins.voice` stores `subscription_key`, `region`, `voice_name`, `style`, `role`, and optional proxy.
The plugin creates XML-escaped SSML and requests Azure MP3.

It validates MIME, bytes, and file headers, then writes `data/voice/audio/`.
The cache limits are 2048 entries, 256 MiB, and 7 days.
Identical input and voice settings share a generation lock.
[Voice README (Chinese)](../../plugins/voice/README.md) describes voice defaults and resource budgets.

## 🔭 Astronomy and research

### `apod`: NASA Astronomy Picture of the Day

APOD fetches the current NASA Astronomy Picture of the Day page.
It returns an image or video link, title, and description.

```text
/apod
/每日一天文图
/apod help
```

The command takes no arguments. Its default source is `https://science.nasa.gov/apod/`.
Results include image or video links, title, description, date, credit, and source-page link.
`config.plugins.apod.url` and `allowed_hosts` configure the page and additional media hosts.

Built-in hosts are `science.nasa.gov`, `assets.science.nasa.gov`, and `apod.nasa.gov`.
A configured `astropix.html` entry is read from the default homepage instead.
Daily at 13:30, Core `broadcast` sends to the schedule's target groups.
Set them in deployment config `plugins.apod.schedules.apod_daily.group_ids`; otherwise Core uses `default_group_ids`.
When this scheduled task fetches a picture, it also offers the picture (title, explanation, and the locally cached image, with tags `astronomy` and `apod`) to the proactive material ledgers listed in deployment config `plugins.apod.offer_scopes`; nothing is offered by default, and a manual `/apod` never offers.

Pages, redirects, and media pass HTTPS, public-DNS, response-size, MIME, dimension, and pixel checks.
The cache is in `data/apod/`.
[APOD README (Chinese)](../../plugins/apod/README.md) defines the complete network boundary.

### `arxiv_filter`: arXiv selection and summaries

arXiv Filter fetches `astro-ph/new` and selects papers with a local model.
It sends recommendations and gives positive papers to the Codex `astro-ph` session for Chinese summaries.

```text
/arxiv
/论文
/arxiv help
/arxiv feedback <序号|arXiv 编号> <相关|不相关>
```

Replies show the source-list date. Inference caches are isolated by that date.
Codex task identity combines source-list date and normalized paper-link set.
The same task can reuse completed summaries or running state.

Weekday checks run every half hour from 10:00 through 19:30. The final check runs at 20:00.
Delivery state is in `data/arxiv_filter/update_status.json`; each day's filtered papers and scores are in `data/arxiv_filter/candidates/<date>.json`.

`/arxiv feedback` records feedback on one filtered paper: in private chat it goes to that person's `data/arxiv_filter/feedback/u<QQ ID>.jsonl`, in a group to that group's `feedback/g<group ID>.jsonl`.
After a scheduled check filters the day's papers (also when there are no target groups and no list is pushed), the papers are offered to `xiaoqing_companion` ledgers: each ledger is re-ranked by its own feedback with a nearest-neighbor pass (sentence vectors from the k-NN model at `model.knn_path`) and gets the top two; one ledger's feedback never changes another's ranking.
Each paper carries tags: the field `astro-ph` followed by the keywords found in its title; `plugins.arxiv_filter.offer_keywords` replaces the keyword list.
The day's offers are done only when every item gets an answer from its ledger (accepted, or refused with a reason); without `xiaoqing_companion` installed and enabled there is no ledger to offer to, which also counts as done. When the ledger is there but does not answer this time (timed out or failed), the list is still pushed, the filtered papers are saved with the date in the delivery state `update_status.json`, and the day's later scheduled checks re-offer from that snapshot without fetching, filtering, or pushing again; ledgers that already accepted a paper deduplicate it. When the ledger plugin happens to be absent during a re-offer (reloading, temporarily disabled), that round offers nothing and the day stays pending.

`plugins/arxiv_filter/config.json` sets model path, threshold, batch size, maximum length, arXiv URL, proxy, TLS, and timeout.
Model-path priority is CLI `--model-path`, then `ARXIV_MODEL_PATH`, then configuration `model.path`.
Backends support Transformers, KNN, and multi-interest.
Production assets must include matching configuration, weights, and tokenizer.
[arXiv Filter README (Chinese)](../../plugins/arxiv_filter/README.md) supplies the inference CLI and asset list.

### `ads_paper`: SciX literature research and research materials

ADS Paper uses SciX, the successor to NASA ADS, to combine paper search, abstracts, statistics, citation networks, citation export, AI summaries, and personal research-material management under `/paper`.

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

An `ID` is a bibcode, an arXiv identifier, a DOI, or a SciX, ADS, arXiv, or doi.org link.
Search, abstracts, statistics, citations, and related papers support groups and private chat.
Notes, ideas, topics, deadlines, daily recommendations, author identity, and personal libraries use private-user scope.

`/paper me` records your SciX author identity (ORCID or author name). The scheduled task `ads_paper_offers` (daily at 09:00, `silent`) uses it to look up new papers citing yours, and together with new papers in your research topics and deadlines within a week, offers them to your private proactive material ledger.
Deadlines come from local data only and are offered to everyone before any SciX query, so a slow query cancelled at the callback time limit cannot hold them back; their importance (0.9) ranks them above papers, so they still get in while the previous day's papers fill the source's quota. Each item carries tags: its kind first, and for new papers in your research topics, the topic keywords after it. Deleting one with `/paper deadline del` (rescheduling is deleting the old one and adding the new one) withdraws its unspoken reminder from the ledger through `companion.retract`.

`search` and `stats` take a SciX query such as `bibstem:NatAs collection:planetary year:2020-2024 property:refereed`.
`search` reports the total number of matches and pages through them, 1–25 papers per page; `--abs` adds an abstract excerpt and `--hl` adds the matching sentences from the abstract and body, and a page with either holds at most 10 papers.
`stats` reports the total, citation statistics, and the distribution by year, document type, journal, and keyword.
`abstract` returns the original abstracts of up to 8 papers; an abstract the SciX API withholds comes from the arXiv preprint or Europe PMC, with its source labeled.

`secrets.plugins.ads_paper.ads_token` supplies the SciX API token.
Project providers and model profiles support the AI `summary` route.

JSON data is in `data/ads_paper/`. Personal BibTeX files use `references_<user_id>.bib`.
State writes use atomic files and isolation of damaged copies.
[ADS Paper README (Chinese)](../../plugins/ads_paper/README.md) covers query syntax, list options, abstract sources, and data files.

### `astro_tools`: Astronomy calculations

Astro Tools uses Astropy, SciPy, and SIMBAD for immediate calculations and object queries.

```text
/astro time now|iso|jd|mjd|unix ...
/astro coord ...
/astro convert <值> <源单位> <目标单位>
/astro redshift <z>
/astro formula [list|dm|redshift|luminosity|flux|blackbody|parallax]
/astro formula [schwarzschild|stellar_luminosity|stellar_lifetime]
/astro formula calc <schwarzschild|luminosity|lifetime> <太阳质量>
/astro obj <太阳系对象|SIMBAD 名称>
/astro const [c|g|h|k|sigma|me|mp|m_sun|r_sun|l_sun|au|pc|ly|h0]
```

Time supports ISO, JD, MJD, and Unix.
Coordinates support ICRS, Galactic, and geocentric true ecliptic.
Redshift accepts `0 ≤ z ≤ 1100`.
Planck18 supplies comoving, luminosity, and angular-diameter distances, lookback time, and universe age.

Formula references cover dispersion measure, redshift, luminosity distance, flux density, blackbody radiation, parallax distance, Schwarzschild radius, main-sequence mass–luminosity relations, and lifetime.
`formula calc` accepts positive solar masses and calculates Schwarzschild radius, main-sequence luminosity, or main-sequence lifetime.
Built-in objects include the Sun, Moon, and eight planets from Mercury to Neptune.
Other names use SIMBAD.

Constants cover light speed, gravitation, Planck, Boltzmann, Stefan–Boltzmann, electron and proton masses, solar mass/radius/luminosity, AU, parsec, light-year, and approximate Hubble constant.
The plugin reuses Core timezone and HTTP session. It generates results immediately.
[Astro Tools README (Chinese)](../../plugins/astro_tools/README.md) supplies inputs and dependencies.

### `dict`: Offline Chinese–English astronomy dictionary

Dict uses distributed `r241020` data for bidirectional exact or fuzzy queries.

```text
/dict galaxy
/dict 星系
/dict "fast radio burst" --exact
/dict galaxy --page 2
/dict star --size 20 --page 3
/dict -- -example
```

Query ranking is exact original match, case-insensitive complete match, prefix, word boundary, then ordinary substring.
Shorter terms rank first within the same class.
`--exact` keeps complete source terms and supplies at most 5 suggestions when a complete match is absent.
`--page` sets page number.

`--size` sets 1–100 entries per page.
Replies contain totals, page numbers, and stateless pagination commands.
`-e`, `-p`, `-n`, `--num`, and `--page-size` are also valid.
`--` ends option parsing.

Input with CJK Unified Ideographs uses Chinese-to-English data. Other input uses English-to-Chinese data.
Distributed assets are `astrodict_ec.txt`, `astrodict_ce.txt`, and `assets/manifest.json`.
The first query checks bytes, lines, SHA-256, UTF-8, columns, and duplicates.

Later queries cache parsed results by file identity.
[Dict README (Chinese)](../../plugins/dict/README.md) supplies sources and use conventions.

### `chime`: CHIME/FRB repeater catalog

CHIME queries the repeater catalog and identifies new repeaters and bursts relative to a local notification baseline.

```text
/chime
/chime list
/chime FRB20180916B
/chime help
```

The default query shows updates since the last successful notification.
`list` shows the latest 5 FRBs.
Canonical-name queries show time, DM, RA, DEC, and SNR.
Checks run daily at 09:00 and 21:00, with individual acknowledgement for each schedule target group.

`data/chime/chime_history.json` stores the baseline.
`data/chime/chime_delivery.json` stores pending work and per-target state.
Manual queries use a 5-minute cache. Scheduled checks fetch a new catalog.

[CHIME README (Chinese)](../../plugins/chime/README.md) describes the source and at-least-once delivery semantics.

## 🧩 Execution, operations, and servers

These plugins call local processes, remote hosts, or game servers.
Deployment boundaries combine Bot administrator permissions, minimum system permissions, explicit directories, and controlled networks.
Group output is visible to all group members.

### `codex`: Codex CLI background tasks

Codex lets Bot administrators manage the local Codex CLI from private or group chat.
Results return to the initiating conversation.
Each label has an independent directory, Codex thread, queue, and conversation record.
One label executes serially. Different labels can execute concurrently, up to `max_parallel_jobs` running tasks (default 2).

```text
/codex create <name> [cwd:<path>]
/codex <name> <任务>
/codex list
/codex status [name]
/codex cancel <name> [job_id]
/codex clear <name>
/codex delete <name> [--force] [--protected]
```

`config.plugins.codex` configures CLI path, default directory, allowed roots, sandbox, approval policy, concurrency, queues, deadlines, protected sessions, arXiv summary sessions, and the model for travel postcard jobs (`travel_model`).
`xiaoqing_life` travel postcard jobs run through `codex.travel_postcards` in the fixed session `life-travel`, and the results go back to the life plugin.
Once the daily arXiv summary is written, its text (up to 2000 characters, tagged `arxiv` and `astro-ph`) is also offered to the `xiaoqing_companion` ledger of each group or private chat that received it, once per day; other job results only go back to the chat.
`data/codex/` contains `sessions.json`, per-session `conversation.jsonl`, task artifacts, images, output, and deleted-session archives.
`xiaoqing_agent` uses one `agent-<chat>` session per QQ chat; on `/xc reset` (the plugin declares `forget`) that session is deleted with its conversation log, artifacts, history archives, and long-output archives, and no archive is kept.
Paths, output, images, queues, processes, and disk have separate budgets.
Unload and shutdown cancel process trees and save state.
[Codex README (Chinese)](../../plugins/codex/README.md) defines budgets and the arXiv service contract.

### `shell`: Local single-command execution

Shell lets Bot administrators run one command on the Bot host from private or group chat.
Group output is visible to all members.
Each call creates an independent process with its own working directory and environment state.

```text
/shell <命令>
/shell list
/shell help
```

Aliases are `/sh` and `/exec`.
`config.plugins.shell.terminal` selects `direct` or `git-bash`.
Set an explicit Git Bash `executable`. Git Bash starts with `--noprofile --norc -c`.

`secrets.plugins.shell` configures first-entry allowlists, `replace`/`extend` mode, timeouts, and the all-entry switch.
Pattern checks cover command chaining, pipes, substitution, multiple lines, redirection, and high-risk features.
Standard output and standard error share one capture budget.
QQ output uses head/tail previews.

Timeout and cancellation remove the process tree.
[Shell README (Chinese)](../../plugins/shell/README.md) supplies path rules and examples.

### `qingssh`: Remote SSH sessions

QingSSH supplies Bot administrators with SSH profiles, `~/.ssh/config` import, persistent sessions, streamed output, remote termination, and image viewing.
It supports private and group chat.
Group server creation permits key or SSH Agent authentication. Password entry uses private chat.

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

Send POSIX Shell commands directly in connected sessions.
`cd` changes the working directory. `停止` terminates the current remote process group.
`showimg <path-or-pattern> [--page N]` downloads remote images.

`退出` closes the connection.
`showimg` supports `./`, relative or absolute directories, and `*`, `?`, `[]` in the final filename component.
Matching images use filename lexical order, with 5 images per page.
Replies supply previous/next commands and show each image's global index and remote filename.

Sessions are isolated by user, conversation, and server.
In groups, only the administrator who opened the connection supplies session input.
Idle timeout is 10 minutes.

Profiles are in `data/qingssh/servers.json`. Passwords use Core secret references.
Host keys use strict `known_hosts` validation.
Single-hop `ProxyJump` and structured `ssh -W` are supported.
Long output archives are in `data/qingssh/command_outputs/`.
[QingSSH README (Chinese)](../../plugins/qingssh/README.md) describes authentication, output, and lifecycle budgets.

### `jupyter`: Persistent Python kernels

Jupyter supplies Bot administrators with Python execution, persistent kernels, REPL buffers, and kernel management in private and group chat.
Each user has an independent kernel in each conversation.

```text
/py print("hello")
/py -t 60 print("bounded")
/py repl
/kernel status|start|restart|shutdown
```

Execution timeout is 0.1–600 seconds, default 30 seconds.
REPL idle timeout is 10 minutes. It supports `run`, `show`, `clear`, `help`, and `退出`.
Budgets cover code size, buffer lines, text output, image count, image size, pixels, and global kernel count.

Kernels start on demand and pass readiness checks. An idle monitor removes idle kernels.
Shutdown stops the monitor, then closes active kernels.
[Jupyter README (Chinese)](../../plugins/jupyter/README.md) describes installation extras and all budgets.

### `minecraft`: Minecraft RCON and log forwarding

Bot administrators can connect Java Edition RCON from private or group chat.
The connection belongs to that conversation.
Group members can use `/mc say` and `/mc tell` to chat with players, and `/mc list` to view online players.
Connect, disconnect, and other server commands are for Bot administrators.

```text
/mc connect <配置名>
/mc status
/mc list
/mc say <消息>
/mc tell <玩家名> <消息>
/mc run <服务器命令>
/mc disconnect
```

`config.plugins.minecraft.servers.<profile>` stores host, port, and `log_file`.
`secrets.plugins.minecraft.<profile>` stores the matching RCON password.
Each conversation has one connection. Commands execute under its connection lock.
`/mc say` and `/mc tell` use `tellraw` text components with the sender's QQ name.
Selectors and commands within messages remain text.

With a log file, the scheduled task detects chat, join, leave, death, and advancement events every 5 seconds.
It forwards them to the connection's conversation.
Groups receive forwarding when they are log-schedule targets: deployment config `plugins.minecraft.schedules.check_log.group_ids`, or `default_group_ids` when that is unset.
Other groups receive a command-only explanation at connection time.

Cursors are in `data/minecraft/log_cursors/` and commit after delivery acknowledgement.
RCON uses plaintext. Production connections should use loopback, SSH tunnels, or protected networks.
[Minecraft README (Chinese)](../../plugins/minecraft/README.md) defines protocol and forwarding budgets.

## 🧩 Content and external services

### `url_parser`: Single-URL previews

Dispatcher calls URL Parser. Its manifest command list is empty.
When the complete cleaned message is one HTTP/HTTPS URL, it extracts title, description, and preview image.

```text
https://example.com/article
```

Titles come from `<title>`.
Descriptions come from standard description, Open Graph, or Twitter Card metadata.
Images come from `og:image` or `twitter:image`.
Pages and images use separate public clients without credentials.

Every request and redirect revalidates URL, DNS, and target address.
HTML limit is 2 MiB. Image limits are 5 MiB, 20 million pixels, and 120 frames.
At most 4 page previews run concurrently.

`data/url_parser/url_previews/` has limits of 128 entries, 128 MiB, and 7 days.
[URL Parser README (Chinese)](../../plugins/url_parser/README.md) describes metadata priority and the supported page types.

### `github`: GitHub Trending

GitHub parses the official Trending page for daily, weekly, and monthly repositories.

```text
/github
/github daily
/github weekly
/github monthly
/github help
```

Aliases are `/gh` and `/trending`.
One fetch parses at most 50 article nodes. QQ shows at most 10 complete repository blocks.
Daily results go to default groups at 08:30.
The scheduled task `github_offers` (daily at 09:30, `silent`) takes the first two repositories in page order whose name, description, or language contains a keyword (default `ai`, `llm`, `agent`, `python`; `plugins.github.offer_keywords` replaces them), tags each with `github` and the matched keywords, and offers them to the proactive material ledgers listed in deployment config `plugins.github.offer_scopes`; by default it offers nothing and does not fetch.

Current pointers are in `data/github/trending_<range>_latest.json`.
Dated snapshots are in `data/github/history/`, retaining 90 per range.
`secrets.plugins.github.proxy` can configure an HTTP/HTTPS proxy.
Each command and scheduled task performs a complete fetch transaction.

[GitHub README (Chinese)](../../plugins/github/README.md) describes parsing and proxy boundaries.

### `earthquake`: Earthquake alerts

Earthquake reads recent China Earthquake Networks Center rapid-report Weibo records.
Manual commands show the latest report. Scheduled tasks send new events of magnitude 4.0 or greater.

```text
/earthquake
/earthquake latest
/earthquake help
```

Every 5 minutes, it scans Weibo cards, resumes pending delivery, then processes new events.
Each schedule target group receives individual delivery acknowledgement.
`data/earthquake/` stores Weibo cursors, recovery checkpoints, pending events, and image caches.
Structurally invalid state goes to `*.corrupt-*` evidence copies.

Recovery uses valid checkpoints.
Images are restricted to Sina image HTTPS domains.
Weibo responses, text, and images use bounded parsing.
Alerts supply notifications.

Use authoritative official information for emergency decisions.
[Earthquake README (Chinese)](../../plugins/earthquake/README.md) describes cursors and networking.

### `flickr`: Public photography browsing

Flickr uses the official REST API for daily selections, public search, Flickr Commons, public user photos, and public albums.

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

Search sorts are `relevance`, `interesting`, `new`, and `old`.
Capture dates accept `YYYY-MM` or `YYYY-MM-DD`.
License filters are `any`, `cc`, and `public-domain`.
Default `any` includes all public license types.
Each reply keeps author, license name, license link, and Flickr photo page.
Image use follows the rights on that photo page.

Browse state is isolated by private user or group/user pair and lasts 15 minutes.
`/flickr more` retrieves 1–5 images.
The API key is at `secrets.plugins.flickr.api_key`.
Images download only from `live.staticflickr.com` and pass HTTPS-domain, MIME, byte, pixel, dimension, and frame checks.
`data/flickr/images/` has limits of 256 entries, 256 MiB, and 1 hour.
[Flickr README (Chinese)](../../plugins/flickr/README.md) supplies commands, key application, licensing, and troubleshooting.

### `twitter`: X/Twitter image cache

Twitter fetches account images into a local cache and randomly sends pending images from the current cycle.

```text
/twimg
/twitter
/推特
/tw_fetch
/抓取推特
```

Random delivery is public. Fetch commands are for Bot administrators.
Daily background fetching runs at 03:00 in Core `silent` mode.
Manual and scheduled calls share one task.
When a fetch round finds new images, the newest one (tags `meme` and `fun`, importance 0.4) is offered to the proactive material ledgers listed in deployment config `plugins.twitter.offer_scopes`, at most one per ledger per day; nothing is offered by default.

`secrets.plugins.twitter` stores `user_id`, GraphQL headers, cookies, proxy, and `max_pages`.
The first fetch traverses the timeline.
Later fetches stop after two successive pages contain zero new images.
At most 4 downloads run concurrently.

Cache limits are 5000 entries, 2 GiB, and 90 days.
Images are in `data/twitter/images/`. Confirmed cycle state is in `data/twitter/posted.txt`.
[Twitter README (Chinese)](../../plugins/twitter/README.md) defines authentication fields and media-domain budgets.

### `signin`: Yingshijufeng remote sign-in

Signin uses one deployer-supplied shared Youzan/Yingshijufeng credential set for administrator manual sign-in and daily sign-in.

```text
/signin yingshi
/签到 yingshi
/signin y
/signin help
```

`scheduled_yingshi` runs daily at 00:30 in the scheduler timezone.
The plugin uses sequential concurrency. The shared account accesses the remote service in call order.
`secrets.plugins.signin.yingshijufeng` stores `app_id`, `kdt_id`, `access_token`, and `sid`.

The plugin accesses fixed origin `https://h5.youzan.com`.
It obtains a sign-in ID, submits sign-in, then shows description, cumulative count, and rewards.
[Signin README (Chinese)](../../plugins/signin/README.md) defines credential hierarchy and response boundaries.

### `adnmb`: Public A Island browsing and feeds

ADNMB browses public timelines, boards, threads, replies, and anonymous subscriptions.
It derives an anonymous UUID for each QQ user.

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

Browsing uses options on the root command, in any order. Subscriptions use the `feed` subcommands, written in Chinese as `订阅 列表|添加|删除`.

`secrets.plugins.adnmb.uuid` can set a deployment seed. Each QQ user's subscription UUID derives from the seed and their QQ ID.
Without the setting, the seed is the plugin's image cache directory.
`data/adnmb/images/` has TTL, entry-count, and byte limits.
Remote images pass MIME, dimension, and pixel checks.
[ADNMB README (Chinese)](../../plugins/adnmb/README.md) describes network and identity boundaries.

## 📌 Tools and entertainment

### `choice`: Random selection

Choice supplies bounded random sampling with duplicate weighting, multiple selection with replacement, and unique selection.

```text
/选择 <问题> <选项1> <选项2> ...
/选择 <问题> <选项...> -n <1-10>
/选择 <问题> <选项...> -n <数量> -u
/选择 "今天吃什么" "ice cream" 火锅
```

Aliases are `/choice`, `/决定`, and `/抽奖`.
Default mode keeps duplicate weights. `-u`/`--unique` deduplicates by text first.
`--` ends option parsing.

Candidate-position count is 2–50.
The plugin uses the system random source and completes each selection in memory.
[Choice README (Chinese)](../../plugins/choice/README.md) defines all length limits.

### `color`: Traditional and stellar colors

Color queries 526 Chinese traditional colors, stellar spectral colors, and administrator-defined colors in the current conversation scope.
It can generate PNG color cards.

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

Direct queries recognize names, toneless pinyin, HEX, three-channel RGB, four-channel CMYK, and main-sequence spectral types.
Catalogs and name/pinyin searches show 20 colors per page. Spectral catalogs show 30.
Replies supply copyable pagination commands.

For RGB, HEX, or CMYK without an exact record, the plugin converts input to D65 CIE L\*a\*b\*.
It returns the closest catalog color by CIE76 difference.
Semantic subcommands and `-n/-r/-x/-c/-a/-s/-t/-w/-d` options are available.
Queries support private and group chat.

Custom writes and deletions are for Bot administrators.
Names can contain spaces.
Groups store colors by group ID. Private chat stores them by user.

Each scope permits 200 records and 256 KiB.
Distributed assets are `color.json` and `stellar_colors.txt`.
Loading checks counts, uniqueness, and fields.
`data/color/images/` has limits of 256 entries, 32 MiB, and 30 days.

[Color README (Chinese)](../../plugins/color/README.md) supplies conversion formats and sources.

### `wolframalpha`: Wolfram|Alpha calculations

Wolfram supplies public mathematics, physics, chemistry, unit conversion, and public-data queries.

```text
/alpha 1+1
/wa sin(pi/4)
/alpha --mode=step integrate x^2
/alpha --mode=complete population of China
```

Modes are default `simple`, XML step solutions `step`, and JSON Result pods `complete`.
`cp` abbreviates `complete`. Query limit is 500 characters.
`secrets.plugins.wolframalpha.appid` stores the App ID.

Requests use the fixed Wolfram|Alpha HTTPS API, with a 30-second total timeout and at most 2 concurrent requests.
Responses permit 1 MiB and 20 result items.
[Wolfram|Alpha README (Chinese)](../../plugins/wolframalpha/README.md) defines interface and response budgets.

### `guess_number`: Number-guessing sessions

Guess Number uses Core sessions for short private and group games.

```text
/猜数字 [简单|普通|困难|地狱]
/猜数字 status
/猜数字 restart
```

After startup, send ASCII decimal numbers directly.
`状态` shows progress. `退出` ends the game.
Sessions expire after 3 idle minutes.

| Difficulty token | Range | Attempts |
|---|---:|---:|
| 简单 (easy) | 1–50 | 10 |
| 普通 (normal) | 1–100 | 7 |
| 困难 (hard) | 1–200 | 8 |
| 地狱 (extreme) | 1–1000 | 10 |

Sessions store target, dynamic bounds, attempt count, history, and difficulty.
Format errors keep the current attempt.
[Guess Number README (Chinese)](../../plugins/guess_number/README.md) defines session ownership and input boundaries.

### `qingpet`: QQ group pets

QingPet isolates pets, users, inventory, economy, social data, activities, and trades by QQ group.
Members care for and interact with pets.
Group administrators manage settings, activities, and plugin users.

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

Trades, treatment, rewards, tasks, activities, and shows use transactions or idempotency identifiers.
The `users` table owns coins and friendship points. Asset changes also enter `asset_ledger`.
State decay, shows, and weekly activities publish group results through Core `targeted` mode.

Daily reset and listing expiry use `silent` mode.
SQLite is at `data/qingpet/qingpet/qingpet.db`.
Private chat automatically selects the group when the account has one pet.
With pets in multiple groups, users put the group ID after the subcommand and before other arguments, for example `/宠物 任务 领取 <群号>`.

[QingPet README (Chinese)](../../plugins/qingpet/README.md) and [quick start (Chinese)](../../plugins/qingpet/QUICKSTART.md) describe growth thresholds, group settings, and deployment acceptance.

### `echo`: Echo and greeting example

Echo supplies bounded text echo, user greetings, and a minimal plugin example.

```text
/echo <文本>
/回显 <文本>
/hello
/你好
```

`/echo` keeps newlines and tabs. Body length follows the Core single-message QQ text budget.
Other control characters cause argument errors.
`/hello` reads and validates the current QQ ID.

The plugin exports only `handle()`.
Configuration, credentials, network calls, data files, and schedules are empty sets.
[Echo README (Chinese)](../../plugins/echo/README.md) supplies the minimal entry structure.

### `example_source`: Example source following the integration convention

An example plugin written to the three steps of [Connecting a new source](03-plugin-development.md#connecting-a-new-source). It ships with the repository and is not loaded by default (`enabled` is `false` in `plugin.json`).

```text
/relay send <QQ号> <内容>
/relay list
/带话 ...
```

`send` (`effect: send`) offers a note into the other person's proactive material ledger, and XiaoQing brings it up in her private chat with him; when his ledger is off the note is only stored, for him to read with `list` (`effect: read`). In unattended scheduled runs `send` waits for the owner's approval. Forgetting a person deletes the notes left for him. Data lives in `data/example_source/notes/u<QQ>.json`.
[Example Source README (Chinese)](../../plugins/example_source/README.md) explains how to enable it.

## ⌨️ Command entry index

This table comes from plugin `plugin.json` files and lists all top-level commands, aliases, permissions, and scenes.
Use `/help <command>` for subcommands, arguments, and examples.
The table lists the permission of each top-level command. Subcommands can set stricter permissions; see each plugin entry. In those entries, "group administrator" includes the current group owner, group administrators, and Bot administrators.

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

Times use `config.timezone`, default `Asia/Shanghai`, except entries that carry their own timezone (`xiaoqing_life` travel postcards follow Beijing time).
`broadcast` sends one result to schedule target groups: deployment config `plugins.<plugin>.schedules.<schedule ID>.group_ids` first, then the entry's `group_ids`, then `default_group_ids`.
`targeted` returns individual private or group targets. `reply` returns the chats where requests were made and sends back there. `silent` executes with zero message delivery.
See [schedule fields](03-plugin-development.md#schedule-fields).

| Plugin | Handler | Time | Delivery | Function |
|---|---|---|---|---|
| `apod` | `scheduled` | Daily 13:30 | `broadcast` | Send the daily astronomy image. |
| `arxiv_filter` | `scheduled_check` | Weekdays 10:00–19:30, every half hour | `broadcast` | Check the daily list and send recommendations. |
| `arxiv_filter` | `scheduled_final_check` | Weekdays 20:00 | `broadcast` | Final daily check |
| `chime` | `scheduled_check` | Daily 09:00, 21:00 | `targeted` | Check repeater-catalog updates. |
| `earthquake` | `scheduled` | Every 5 minutes | `targeted` | Send new magnitude 4.0 or greater reports. |
| `github` | `scheduled` | Daily 08:30 | `broadcast` | Send daily Trending. |
| `github` | `scheduled_offers` | Daily 09:30 | `silent` | Offer matching daily Trending repositories to proactive material ledgers (fetches only when `offer_scopes` is set). |
| `minecraft` | `scheduled` | Every 5 seconds | `targeted` | Forward server-log events. |
| `pendo` | `scheduled` | Every minute | `targeted` | Event and task reminders |
| `pendo` | `scheduled_daily_briefing` | Every minute | `targeted` | Daily briefing at each user's local time |
| `pendo` | `scheduled_diary_reminder` | Every minute | `targeted` | Journal reminder at each user's local time |
| `pendo` | `scheduled_migrate_todos` | Minute 05 every hour | `targeted` | After a user's local date changes, roll over yesterday's incomplete planned tasks (once per user per day). |
| `pendo` | `scheduled_prune_operation_logs` | Daily 00:15 | `silent` | Remove expired operation logs and undo snapshots. |
| `pendo` | `scheduled_weekly_finance_summary` | Every minute | `targeted` | Weekly finance summary, user-local Sunday 21:00 |
| `pendo` | `scheduled_month_end_finance_summary` | Every minute | `targeted` | Monthly finance summary, user-local month-end 21:00 |
| `pendo` | `scheduled_cleanup_demo_data` | Minute 15 every 6 hours | `silent` | Remove expired Web demo data. |
| `qingpet` | `scheduled_decay` | Every minute | `targeted` | Pet-state decay |
| `qingpet` | `scheduled_daily_reset` | Daily 00:00 | `silent` | Reset daily state. |
| `qingpet` | `scheduled_trade_expiry` | Every 5 minutes | `silent` | Settle expired trade listings. |
| `qingpet` | `scheduled_pet_show_settlement` | Every minute | `targeted` | Settle expired shows. |
| `qingpet` | `scheduled_weekly_activity` | Monday 10:00 | `targeted` | Settle weekly activities. |
| `qingssh` | `cleanup_orphans` | Every minute | `silent` | Disconnect SSH connections without active sessions. |
| `signin` | `scheduled_yingshi` | Daily 00:30 | `broadcast` | Daily Yingshijufeng sign-in |
| `twitter` | `scheduled_fetch` | Daily 03:00 | `silent` | Fetch new images in the background. |
| `xiaoai` | `scheduled_auth` | Every 30 minutes | `targeted` | Check Mi Home and XiaoAi authorization and renew it; send a private reminder when a new login is required. |
| `xiaoqing_chat` | `scheduled_daily_life` | Daily 05:30 | `silent` | Plan the persona's small daily-life events from the persona card and routine. |
| `xiaoqing_chat` | `scheduled_life_memes` | Minutes 07 and 37 every hour | `silent` | Import memes collected by `xiaoqing_life` into the emoji library (`life.enable_life_memes`). |
| `xiaoqing_chat` | `scheduled_memory_sync` | Minutes 13 and 43 every hour | `silent` | Sync pending messages and note updates. Retry when the memory service becomes available. |
| `xiaoqing_chat` | `scheduled_proactive` | Every 20 minutes | `targeted` | Speak up in a quiet group as a member. Controlled by `proactive.enabled`, which the shipped behavior configuration turns on. |
| `xiaoqing_chat` | `scheduled_urgent_proactive` | Every minute | `targeted` | Check right away, with the same flow as proactive messages, the chats whose ledger just accepted high-importance or soon-due material; does nothing when no chat was woken. Target groups are resolved by its own schedule ID `xiaoqing_chat.urgent_proactive`. |
| `xiaoqing_chat` | `scheduled_life_followups` | Every 5 minutes | `reply` | When a video a friend asked her to watch is done, go back to that chat with a line or two while she is awake (`life.enable_watch_requests`). |
| `xiaoqing_life` | `scheduled_tick` | Every 15 minutes | `silent` | Decide from routine, budget, and interests whether to browse. Browsing runs in a background task. Requires `enabled`, default off. Afterwards, publish new experiences to the unified memory. |
| `xiaoqing_life` | `scheduled_travel` | Hourly, Beijing time | `silent` | When the day has no travel postcards yet, ask Codex in the background to draw and archive them. Requires `enabled` and `travel_enabled`. |
| `xiaoqing_memory` | `scheduled_tick` | Every 30 minutes | `silent` | Flush recall counters. Consolidate scopes with new events in the background at night or on backlog; once a day inside the night window, also rewrite the self page, verify notes and prune everything. No consolidation while `enabled` is off. |

Pendo briefings, journal reminders, and financial summaries run every minute.
They determine due status in each user's timezone.

## 💾 Plugin data and backups

Default runtime-data location:

```text
data/<plugin_name>/
```

Back up data according to ownership:

| Type | Examples | Backup focus |
|---|---|---|
| SQLite | Pendo, QingPet | Main database, WAL, SHM, consistency checks |
| Atomic JSON | Chat, Smalltalk, CHIME, Earthquake | Main files, backups, isolated copies |
| Media cache | APOD, Twitter, URL Parser, Color, Voice | Capacity, TTL, file identity, rebuild capability |
| Sessions and artifacts | Codex, QingSSH | Indexes, conversations, archives, task output |
| Model assets | arXiv Filter | Configuration, weights, tokenizer, SHA-256 |

Source synchronization, public configuration, secrets, business data, and logs use separate publication or backup steps.

## ✅ Plugin verification

Manifests and UAT verify runtime command contracts:

```bash
python scripts/run_full_uat.py --plan-only
python scripts/run_full_uat.py --phases ws-matrix --matrix-plugins <plugin_name>
```

Add external-service scenarios with `--include-external --scenario-fixtures <file>`.
Add chat-quality scenarios with `--include-chat-quality`.
UAT reports record command nodes, valid examples, invalid inputs, permissions, state changes, and cleanup results.

Related documents:

- [Plugin development](03-plugin-development.md)
- [Configuration](06-configuration.md)
- [Message flow](08-message-flow.md)
