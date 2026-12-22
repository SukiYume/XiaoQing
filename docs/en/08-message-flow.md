# 08 - Message flow

[中文](../08-message-flow.md) | English

This chapter follows one message through Core. You send `/echo 你好` to XiaoQing in a private chat, and she replies `你好`. The message arrives over the network, is normalized into an event, matched to a command, run by a plugin, and answered. The chapter follows those steps in order and explains what changes in groups, multi-step conversations, and ordinary chat. See [System architecture](02-architecture.md#accounts-scopes-and-reply-targets) for accounts, scopes and reply targets.

> [!TIP]
> Before reading this chapter, skim [Project overview](00-overview.md) for how OneBot, Core, and plugins divide work. When you want to jump from a stage to the exact source file, see [Core modules](04-core-modules.md).

Every message has its own request ID. If a reply is missing or appears twice, use that ID to follow the message through the logs and find where it stopped. These are the main INFO logs for `/echo 你好` sent through a standard HTTP event report. The time, level and some fields are left out:

```text
[3f9a1c2e] core.runtime.dispatcher: message.received channel_id=qq user_id=<redacted> text_length=8
[3f9a1c2e] core.runtime.dispatcher: command.matched plugin=echo command_name=echo args_length=2
[3f9a1c2e] core.app.delivery: send.start action=send_message channel=qq
[3f9a1c2e] core.channels.onebot.transport: send.done transport=HTTP action=send_private_msg target_id=<redacted> message_length=2
```

The shared request ID connects the incoming message, matched command, outgoing action and OneBot confirmation. Logs record only identifiers, lengths and states. User IDs, group IDs, message text and credentials appear as `<redacted>`.

---

## Flow overview

```mermaid
flowchart TD
    A["OneBot / Telegram / Generic"] --> B["Protocol adapter and authentication"]
    B --> C["CanonicalEvent + channel_id"]
    C --> D["ChannelManager\nadmission, queueing, deduplication"]
    D --> E["MessageContext"]
    E --> F["Dispatcher A-G stages"]
    F --> G["Plugin execution gate"]
    G --> H["Result normalization"]
    H --> I["CanonicalAction + channel_id"]
    I --> J["Source adapter"]
    J --> K["Send and receipt settlement"]
```

---

## 1. Network input

Telegram receives updates through polling or a webhook. Generic accepts the canonical JSON format over HTTP or WebSocket; see [the Generic bridge protocol](02-architecture.md#the-generic-bridge-protocol). OneBot supports HTTP reports and WebSocket connections. The following sections trace the OneBot example.

### Passive inbound

- `POST /event` receives HTTP events.
- `WebSocket /ws` receives WebSocket events and sends actions.
- Both entry points share `inbound_token`, the queue, and conversation ordering. They use the same token, share the available queue space, and keep one person's messages in a conversation in order.

Before a standard HTTP event enters the queue, XiaoQing checks the following in order:

1. Bearer token
2. Content type
3. Request body size and JSON parsing
4. OneBot event structure
5. Admission: there is room in the queue and the listener isn't shutting down

A report that isn't a message (a heartbeat, a notice) gets `{}` straight away. If a check fails, the HTTP sender gets one of these responses:

| What happened | HTTP status |
|---|---|
| The token is missing or incorrect | 401, with `{"status": "unauthorized"}` in the response |
| `Content-Type` isn't JSON | 415 |
| The request body is larger than the default 1 MiB limit | 413 |
| The JSON or event content isn't valid | 400 |
| The queue is full | 503, with `{"error": "Inbound event queue overloaded"}` in the response |
| The listener is shutting down | 503, with `{"status": "shutting_down"}` in the response |
| The event handler failed | 500, with `{"error": "Event handler unavailable"}` in the response |

The WebSocket handshake checks the token and returns 401 if it's wrong. Text frames are then handled one by one. A frame that isn't JSON is ignored, an invalid event gets `{"error": "…"}`, a full queue gets `{"error": "Inbound event queue overloaded"}`, and frames that arrive while the listener is shutting down are dropped without a reply.

### Active WebSocket

`OneBotWsClient` connects to `onebot_ws_uri` and passes events to the shared admission path. It reconnects after a disconnection; see [the OneBot WebSocket client](02-architecture.md#onebot-websocket-client) for the reconnect delay and the online notification. The client closes the connection during shutdown.

---

## 2. Event normalization

Different OneBot implementations can use slightly different message formats. The OneBot adapter checks common fields and turns events into one consistent format. This is an event for `/help` sent in a group:

```json
{
  "post_type": "message",
  "message_type": "group",
  "user_id": 123456789,
  "group_id": 987654321,
  "message_id": 456,
  "message": [
    {"type": "text", "data": {"text": "/help"}}
  ],
  "sender": {
    "user_id": 123456789,
    "role": "member"
  }
}
```

`message` can be a string or a list of message segments. XiaoQing converts either one into standard segments: `at` becomes `mention`, `record` becomes `audio`, `face` and `mface` become `sticker`, and the `id` of a `reply` becomes `message_id`. `core.sdk.message` reads the standard text and mention segments and media segments such as images and stickers.

---

## 3. MessageContext

Dispatcher stores the information it needs in a `MessageContext`. This includes the original event and the text left after it removes the Bot's name and command prefix. Fields shown with a `command.` prefix belong to `MessageContext.command`:

| Field | Description |
|---|---|
| `request_id` | ID used to follow the request |
| `event` | Plugin view of the canonical event |
| `text` | Text taken from the message segments |
| `command.clean_text` | Text after removing the Bot's name and command prefix |
| `user_id` | Current user |
| `group_id` | Current group, or empty in private chat |
| `is_private` | Whether this is a private chat |
| `command.has_command_prefix` | The original message starts with a command prefix |
| `command.has_prefix` | The original message starts with a command prefix, contains the Bot's name, or mentions the Bot |
| `command.is_only_bot_name` | The message is only the Bot's name, or only mentions the Bot, and has no image |
| `command.is_at_me` | Whether the Bot was mentioned |
| `command.is_url_only` | `clean_text` is a single HTTP/HTTPS URL |
| `is_empty` | There is no text, media, or mention. Only an active session can receive this message |
| `cached_session` | A copy of the active session from stage A, used only to choose how to handle the message |

`MessageContext` doesn't store administrator permissions. When calling a plugin, Core creates the user's identity, group role, and administrator status (the principal) from the current event.

XiaoQing removes the Bot's name and command prefix in their configured order. The name matches only at the start of the message, ignoring case, and can be followed by whitespace or common punctuation. For example, if you send `小青 /help pendo`:

```text
Input: 小青 /help pendo
After Bot-name processing: /help pendo
After command-prefix processing: help pendo
Router input: help pendo
```

She first removes the name at the start, then the command prefix, and uses `help pendo` to look for a command.

---

## 4. Processing gates

Stage A decides whether to keep processing a message. It continues if any of these are true:

- The message comes from a private chat.
- It starts with a command prefix.
- It contains the Bot's name.
- It mentions the Bot.
- The sender has an active session in this chat.
- `require_bot_name_in_group` is `false`, allowing ordinary group messages that don't call XiaoQing.

If the message only calls the Bot by name (or only mentions it) and has no image, XiaoQing doesn't check for an active session. She handles it as a Bot-name message instead. A message with no text, media, or mention can only go to an active session.

If a group message doesn't meet any of those conditions, its type decides what happens next:

- **Ordinary text** goes to G when the selected provider declares `ambient_chat`. It decides whether to reply. Otherwise the selected provider can observe the message only.
- **A URL on its own:** XiaoQing neither observes nor parses it.

This stage doesn't check whether the group is muted. In a muted group, B doesn't parse URLs and G doesn't handle smalltalk. Commands, messages that only call the Bot's name, and active sessions still work as usual.

Chat plugins also need to know what people are talking about so they can decide when to join in. While it decides whether to keep processing a message, Dispatcher passes any message allowed for observation to the Smalltalk Provider's `observe_message()`. This includes ordinary group messages that don't call the Bot, private-chat text and messages that only call the Bot's name. A URL on its own, text with a command prefix, messages that match a command, and input for active sessions aren't passed to it.

---

## 5. Dispatcher A–G stages

Once a message passes A, Dispatcher checks each stage in order from B until it knows how to handle the message. `/echo 你好` doesn't match B, C, or D, then finds the `echo` command in E. Group messages that don't pass A but are allowed as ordinary chat go straight to G.

### A. Processing gates

This stage creates the message context and decides whether to continue. See [processing gates](#4-processing-gates) for the conditions and when the chat plugin observes the message. Messages sent by the Bot itself are dropped here so they can't trigger a loop.

### B. URL parsing

If `clean_text` is one HTTP/HTTPS URL, Dispatcher calls the plugin with the `url` role. The bundled provider is `url_parser`. It checks the address first and blocks unsafe targets without replying. The plugin must also use safe network interfaces when reading the page. The first check isn't enough on its own. Because URLs are handled here, they don't go to an active session even if the user has one.

### C. Bot-name response

If a message only contains the Bot's name (or mentions it without an image), Dispatcher calls the Smalltalk Provider's `call_bot_name_only()`; see [`call_bot_name_only()`](03-plugin-development.md#call_bot_name_only). This also takes priority over an active session.

If the provider is unavailable or fails, Core picks one of its preset phrases at random: `叫我干嘛`, `嗯？`, `在的~` or `有事吗？`.

### D. Active session

If someone is in a multi-step conversation with a plugin in this chat, Dispatcher passes their message to that plugin:

```python
await plugin.handle_session(request, context)
```

Messages in the same session are processed one at a time. The plugin changes `request.session`, and Core saves the changes when `handle_session()` returns normally; see [Session path](#7-session-path) for the rules. Call `end_session()` to end the session. If `handle_session()` returns `None`, Dispatcher continues looking for a command.

> [!WARNING]
> Don't call `context.update_session()` from `handle_session()`. Core is already updating the session, so a second update raises `RuntimeError`.

Before making this call, Dispatcher checks access again using the [permission model](07-advanced.md#permission-model). If the session's plugin has commands, the person must still be able to use at least one of its top-level commands. If their permission was removed or this chat is no longer allowed, the session closes and XiaoQing tells them they can no longer use this feature here.

If someone sends `退出`, `取消`, `exit`, `quit`, or `q`, Core calls the plugin's [`close_session()`](03-plugin-development.md#close_session) to clean up its resources. Core then ends the session and replies that the conversation has ended. That message never reaches `handle_session()`.

### E. Command

Router uses the command catalog to find the top-level trigger, then checks each subcommand. For example:

```mermaid
flowchart TD
    A["/pendo todo add 写周报"] --> B["plugin: pendo"]
    B --> C["root: pendo"]
    C --> D["child: todo"]
    D --> E["leaf: add"]
    E --> F["arguments: 写周报"]
```

Before calling the plugin:

1. Match the command and any alias. When the message starts with a shortcut for a subcommand, Core puts the path to that subcommand in front of the arguments and then handles it like the full path.
2. Apply the parent command's permission and chat restrictions to each subcommand. A subcommand can be more restrictive, but not less.
3. Use `command_access` to check permission and where the command is being used. It checks `bot_admin` / `group_admin` first, then whether this is a private or group chat. Every command permission check in the project uses this function. A refused command gets a reply saying the permission is insufficient, that a group administrator or owner is required, or that the command isn't supported in this kind of chat.
4. Check the arguments. If they exceed the command's declared `max_args_length` or contain unprintable control characters, XiaoQing replies with an error.
5. Run the callback through the plugin's execution gate. Just before it starts, Core checks the person's primary account and administrator status once more. If the account link or permissions changed while the call was queued, the call doesn't run.

The plugin receives the result in `context.command_invocation`.

The agent also runs commands while doing tasks. It uses `Dispatcher.run_command_text` as the person who started the task. Only the command stage runs, with the same permission and chat checks as a direct message:

- Each call has its own temporary session space, so it doesn't affect the person's existing session. If a command opens a session, the plugin's `close_session()` cleans it up before it's discarded, and a note is added to the end of the result with the state recorded as `incomplete`.
- Every call has its own operation ID. Its request ID follows `original-request-ID.command.<operation-id>`.
- `DeliverySegments` and receipts returned by the command go back to the agent unchanged.
- The plugin that makes the call can't use it to run its own commands.

### F. Command fallback

If a message starts with a command prefix followed by a letter or a Chinese character, but doesn't match a command, Dispatcher explains how to see the available commands. For example, using the default prefix, `/nosuch` returns:

```text
❓ 未知命令: /nosuch
💡 输入 /help 查看可用命令
```

The echoed command word is cut off after 20 characters and ends with `...`.

### G. Smalltalk Provider

Ordinary messages that weren't handled earlier go to the configured `smalltalk_provider`, or to the plugin with the `default_chat` role when none is configured. If that is `xiaoqing_chat`, it decides whether to join in (attention), checks how often it can reply, drafts a response, and checks its links, quotations, and image claims against the available evidence.

When someone directly calls XiaoQing, chat and task handling happen at the same time:

1. `xiaoqing_chat` calls `agent.handle_turn` to ask whether `xiaoqing_agent` should do something for this turn. Chat hands the agent the turn, the persona, the speaking style, and the openings and verbal habits she has repeated lately, and the person's permissions determine which tools it can use.
2. While waiting for the decision, the chat plugin still prepares a reply.
3. If the agent decides this is just a conversation, XiaoQing uses that reply. If the agent takes over, she discards it and the agent writes its reply from the same persona. If the agent is turned off, chooses chat, or its call fails, chat sends its own reply. Chat still finishes, sends, and records the reply for a turn the agent took over, the same way as a chat reply, then reports the delivery result to the agent through `agent.report_delivery`.

Before generating a reply, the chat plugin tries to get two kinds of information. If either isn't available, it continues without it:

- It uses `memory.recall` to get memories for this turn from `xiaoqing_memory`: the speaker's page, group page, related events, what XiaoQing has been doing and remembers, and topics due for a follow-up. In a group it also gets short pages for a few other people in the conversation. In a private chat it also adds the person's current to-dos and events from Pendo's `pendo.current_items`. This step only reads. It needs no model call and changes no record.
- It uses `life.turn_context` to get online experiences, words, and expressions related to the topic from `xiaoqing_life`. This request has a time limit.

After the reply is confirmed as sent and the chat history is saved to disk, `memory.record` adds the message to shared memory and marks the notes used in this turn as used. A draft that is never sent marks nothing.

Ordinary chat stays silent if the provider is unavailable or the call fails.

---

## 6. Router

Router builds the command catalog from manifests that passed validation. Each command and subcommand in the catalog includes:

- Stable code
- Main name, aliases, and the shortcuts that lead straight to this subcommand
- Usage and help
- Permission
- Allowed chats
- Match mode (`match`, `prefix` or `exact`) and the declared effect (`effect`)
- Correct and incorrect examples
- Direct children, the next level of subcommands

When matching a top-level trigger, a larger `priority` goes first, and among equal priorities the longer trigger goes first. A trigger must be a whole word: only whitespace or the end of the message can follow it, and top-level triggers are case-sensitive. If two plugins use the same trigger at the same priority, the plugin that loads later fails to load, and the log shows `plugin.load.failed`. Subcommand shortcuts are matched together with top-level triggers, and the same rule decides their conflicts.

Once activated, a plugin's command catalog can't be changed directly. `/help`, JSON exports, permission checks, and plugin calls all use the same catalog, so the help people see matches the permissions Core checks.

---

## 7. Session path

A session remembers where someone is in a multi-step conversation. Sessions for the same person on different channels, in private chat and in different groups are stored separately. They use these keys:

```text
Private: (channel_id, user_id, None)
Group: (channel_id, user_id, group_id)
```

A plugin creates and uses a session in this order:

```mermaid
flowchart TD
    A["create_session()"] --> B["SessionManager\nsaves initial data"]
    B --> C["Later events enter\nstage D"]
    C --> D["handle_session()\nchanges session"]
    D --> E["Changes saved\non return"]
    E --> F["end_session() or\nidle timeout"]
```

In `handle()` or a background task, use `get_session()` to read the session. It returns a separate copy, so changing the copy alone doesn't save anything, and it also refreshes the idle timer. To make changes, use `update_session(callback)`, which handles updates to the same session one at a time.

Changes made in either `handle_session()` or `update_session(callback)` are saved together when it finishes normally. If it fails or is cancelled, the unfinished changes aren't saved. When a session handler raises an ordinary exception, Core sends the user an error and tries to close the session.

Each key holds only one session, and calling `create_session()` again replaces it. A session belongs to the plugin that created it: Dispatcher uses the plugin name to choose `handle_session()`, then uses the channel, user and group to keep people's data separate. A session expires after `session_timeout` of inactivity; see [Runtime and data](06-configuration.md#runtime-and-data) for the default.

---

## 8. Plugin execution

Commands, sessions, smalltalk, URLs, scheduled tasks, and declared plugin services all use the plugin's execution gate. A call first passes the admission check, then waits for a concurrency slot, then runs, and one total time limit covers all of it:

```mermaid
flowchart TD
    A["Admission check\nclosed / slots held / queue full"] --> B["Wait for a\nconcurrency slot"]
    B --> C["Run the handler"]
    C --> D["Release the slot"]
    T["Total time limit\n(from entering the gate)"] -.-> B
    T -.-> C
```

See [Plugin runtime](02-architecture.md#plugin-runtime) for the gate's concurrency, queueing and shutdown rules, and [execution limits](06-configuration.md#plugin-execution-settings) for the fields and defaults.

When a plugin can't handle a command, Core explains why and includes the request ID for that message:

| What happened | Command reply |
|---|---|
| The queue is full | `⚠️ 插件繁忙，请稍后重试（request_id：…）` |
| Waiting and running took longer than the total time limit | `⚠️ 插件执行超时，请稍后重试（request_id：…）` |
| The plugin execution gate is closed | `⚠️ 插件正在关闭，请稍后重试（request_id：…）` |
| The previous call's synchronous thread hasn't exited and every slot is held, or the account link or permissions changed while the call was queued | `⚠️ 插件当前不可用，请稍后重试（request_id：…）` |

Active sessions use the label `会话插件`. URL parsing logs the reason. Ordinary chat follows G. Both URL handling and ordinary chat omit these execution status messages.

If a plugin doesn't handle an ordinary exception, the command returns an error with the request ID. You can find the matching `public_error` in the logs. A session returns the error and tries to close itself.

---

## 9. Return-value normalization

Message handlers return a list of standard segments. Use `segments("text")` for text, `[]` to finish without a reply, or `DeliverySegments` to attach a receipt. In a session, `None` continues command matching. Core validates each segment's `type` and `data`, then addresses the action to the current user or group.

Each adapter prepares the physical messages. OneBot uses a 3,000-character text limit. Telegram and Generic use a 4,096-character limit for plain text, and Telegram caps the caption on a media message at 1,024 characters and sends the rest as separate text. Core records the resulting parts against one logical receipt. The plugin that creates an image or file must check its path, size, type, and how much data is read. It can use shared tools such as `core.shared.image_validation`.

---

## 10. Outbound delivery

Core looks up the adapter by `CanonicalAction.channel_id`. Telegram uses the Bot API. Generic correlates each action with its receipt. The OneBot adapter converts a private reply to `send_private_msg` and picks a transport for that instance.

- **Standard HTTP event reports and events from active WebSocket** use Core's shared delivery layer.
- **Inbound WebSocket events** send their reply back through the same connection.
- **Action-list responses** go to HTTP clients that sent `X-XiaoQing-Response-Mode: actions`. The client then carries out the actions.

The OneBot adapter tries these transports in order.

1. Use a connected active WebSocket.
2. Use connected inbound WebSockets. If there are several connections, it sends to all of them. If any write succeeds, the message counts as sent.
3. Use HTTP actions.

It tries the next option only after a definite failure. If it can't tell whether the message was sent, it stops to avoid sending it twice. When a plugin sends a proactive message while the active WebSocket has just dropped, the adapter first waits up to 2 seconds for it to reconnect before using another transport.

### HTTP action

`OneBotHttpSender` sends OneBot actions to `onebot_http_base` with a 15-second total limit. If `onebot_token` isn't empty, it uses the token for Bearer authentication.

Replies to standard HTTP events also go through this shared layer. The event response is `{}` only after every reply is confirmed. If sending fails or its result is unknown, the response is 500.

If a development client sets `X-XiaoQing-Response-Mode: actions`, it receives an action list and must carry out those actions. The Bearer token for HTTP event reports is configured separately from the credentials for OneBot's action API.

### WebSocket action

Both active and inbound WebSockets can send actions, but they confirm delivery differently. An active WebSocket waits up to 15 seconds for OneBot to return the same `echo` ID, and a timeout counts as an unknown result. An inbound WebSocket counts a message as sent once the data has been written to the connection.

When sending to all inbound WebSocket connections, `inbound_ws_max_workers` limits how many writes happen at once. Each connection has up to `inbound_ws_broadcast_timeout_seconds` seconds. Connections that time out or fail are closed. If no write succeeds and at least one connection times out, the result is unknown. XiaoQing doesn't resend the message through HTTP.

> [!NOTE]
> `send.start` in the logs only means Core is about to send a message. When OneBot accepts a message sent through active WebSocket or HTTP actions, the logs show `send.done`. If OneBot rejects it, they show `send.rejected`. Success through an inbound WebSocket only means the data was written to the connection. In action-list mode, it only means the response was written to the client. The other side must carry out the action before QQ sends the message.

### Outbound observation

Other plugins can send notifications as XiaoQing. The chat plugin needs to see them so it can understand later replies.

When a plugin sends a private or group message through `context.send_action()`, or a scheduled task sends one, Core calls the provider of `core.observe_outgoing_action` (currently `xiaoqing_chat`) after the shared delivery layer confirms success. It doesn't call this service for a reply returned directly by a plugin.

`xiaoqing_chat` already records its own replies when their receipts commit, so it skips them here. Actions with `CanonicalAction.sensitive`, such as Pendo login codes, aren't sent to the observer either.

### Receipts

Suppose a plugin sends a reminder and must wait until it's really sent before marking it complete. It can put the callbacks that update its state in a `DeliveryReceipt`. Core then passes the actual result to that receipt:

| Delivery result | Callback | How a plugin can use it |
|---|---|---|
| Everything was confirmed | Commit | Save that the reminder, task, or notification is complete |
| Definitely not sent: a single message was rejected, or the first part of a split message was rejected | Rollback | Undo the reserved state |
| There's no way to tell whether it was sent, or a part after the first failed or has no result | Unknown | Record an unknown result instead of risking a duplicate |

Waiting for confirmation before committing state is called commit-after-ack. One receipt tracks every physical action needed for a single reply. If a long reply is split into several messages, Core records the message ID of each confirmed part before recording its delivery result. Once everything is confirmed, the commit callback can read every ID from `message_ids`. `xiaoqing_chat` uses these IDs to match what XiaoQing said to the real messages. If someone quotes any part, it can find the original reply.

If the first part of a long message is definitely rejected, the whole message counts as failed and the rest isn't sent. If a later part fails or its result is unknown, Core still sends the remaining parts and the receipt records an unknown result. If sending is cancelled or raises an error, a message already handed to the transport settles as unknown, and any other settles as a rollback.

During an event, actions a plugin sends are first held in that event's staging queue. Actions with `sensitive` or `bypass_sink` skip the queue and are sent directly (see [Basic types in the API reference](05-api-reference.md#basic-types)). **Being in the queue doesn't mean a reply has been sent.** The receipt settles only after the queued actions are actually sent. If `send_with_receipt` sees that an action has only been stored, it doesn't confirm the receipt. Plugin helpers and network delivery share the same receipt, so a split message isn't counted as successful more than once.

---

## 11. Concurrency and ordering

If you send two commands in a row, XiaoQing handles them one at a time in the same private chat or group. Messages from other users or groups can be processed at the same time.

### Inbound admission

All channels share one scheduler:

- Messages from the same person in a private chat are handled in the order they were accepted.
- Messages from the same person in the same group are also handled in order.
- Different people and different conversations, including different people in the same group, can be processed at the same time.
- Top-level `inbound_workers` limits concurrent event handling. `inbound_queue_size` adds waiting slots. All channels share that capacity.
- OneBot `inbound_ws_max_workers` limits concurrent broadcast writes. Telegram polling waits 1 second and retries the rejected update at its current offset. An overloaded webhook returns HTTP 503.

Every channel adds a message event to `InboundBacklog` when it enters the queue and removes it when processing starts. Entries are separated by conversation and sender. They only provide information and don't affect message order. After 60 seconds, an entry no longer counts as waiting. A plugin that declares the `inbound_backlog` capability (currently `xiaoqing_chat`) can check which messages are still queued from the same person while it handles one.

### Active WebSocket queues

Active WebSocket uses shared admission and limits waiting events to `ws_queue_size` per private sender or group and sender pair. At capacity it drops the oldest waiting event in that queue and logs `inbound.queue.full`. When the capacity shared by all channels is full, active WebSocket drops the newly arrived event and logs `ws.event.dropped`.

### Duplicate messages

Core deduplicates by channel, bot account, group, sender and message ID, and events without a message ID aren't deduplicated. Numeric IDs and their string representations match. The cache retains up to 10000 results for five minutes, evicting the oldest first. A duplicate that arrives during processing waits its turn and is ignored once the first one completes. For acknowledged delivery, a retry can resend explicitly rejected ordinary messages that carry no sensitive data or receipt callbacks. Processing exceptions and uncertain delivery remain failures during the cache window to avoid repeating side effects.

### Dispatcher

`max_concurrency` limits how many messages Dispatcher processes at once. The default is 5. When there are no free slots, accepted messages wait instead of being discarded immediately.

### Plugins

`plugin_execution` also limits each plugin's queue, concurrent calls, total time and synchronous work. See [execution limits](06-configuration.md#plugin-execution-settings) for details.

### Configuration changes

Network listeners and channel connections use credentials loaded at startup, so restart after changing a channel credential. After an administrator updates a secret with `/set_secret`, the administrator list and the settings plugins read use the new snapshot immediately.

---

## 12. Mute semantics

In a group, a Bot administrator can use `/闭嘴` to pause ordinary replies. If you don't choose how long, it defaults to 10 minutes. Use `/说话` to resume them right away. Run `/help 闭嘴` to see how to specify a time.

Muting stops ordinary replies and automatic URL parsing in that group. Mentioning XiaoQing doesn't turn ordinary replies back on. Administrator commands, plugin commands the user has permission to run, messages that only call the Bot's name, and active sessions still follow their own rules. Mute state is kept per channel and only in memory, so it's cleared when XiaoQing restarts.

Plugins can call `context.get_mute_remaining(group_id)` to see how many minutes are left.

---

## 13. Observation and troubleshooting

Find the message with the problem, then copy its request ID from the second set of brackets in `logs/xiaoqing.log`, such as `[3f9a1c2e]`. Search for that ID to follow the message from when it arrived through plugin handling and its delivery receipt.

Where the request ID is created depends on how the message arrived:

- **Active WebSocket:** when the client receives an event.
- **HTTP inbound:** for each `POST /event` request.
- **WebSocket inbound:** for each event frame.
- **Telegram and Generic:** when the event is accepted.

Keep these special cases in mind:

- `inbound.handler.failed` means an accepted event couldn't be processed. Every channel uses this name. `inbound.queue.full` means one active WebSocket conversation had more than `ws_queue_size` waiting events, so the oldest was removed. `ws.event.dropped` means the shared capacity was full and active WebSocket dropped the new event. `inbound.http.rejected` means the HTTP queue was full and the request got 503.
- An inbound result might return after its event was cancelled, be discarded, or be interrupted by shutdown. If it couldn't be sent, its receipt rollback is logged under the original event's ID.
- When a command runs on someone's behalf, `.command.<operation-id>` is added to the request ID from the turn that started it. Each scheduled task run gets a new ID. Log lines that don't belong to a request show `-`.

The two entry points write different logs when something arrives:

- Active WebSocket writes a DEBUG `ws.event.received` (`core.channels.onebot.adapter`) entry for every event. Responses to actions aren't included.
- HTTP inbound writes an `inbound.http.access` (`core.channels.onebot.server`) entry for every request. It shows the `method` (a standard method, or `OTHER`), `status`, `route` (the matching route template, omitted if none matched), and `elapsed_s`. It uses DEBUG for status codes below 400 and WARNING for 400 and above. `POST /event` includes the event's request ID, while other routes show `-`. It doesn't log the request path, query string, headers, User-Agent, or peer address, and it doesn't use aiohttp's own access log.

To see the DEBUG entries, add `{"core.channels.onebot.adapter": "DEBUG", "core.channels.onebot.server": "DEBUG"}` to `logging.levels`, then restart the process. Check these steps in order:

1. Did the message arrive through inbound or the active WebSocket?
2. Did it pass the token and event-model checks?
3. Did `MessageContext` meet the conditions to continue?
4. Which Dispatcher stage did it reach?
5. Which command code did Router find, and did the permission check pass?
6. Are the plugin's execution gate, queue, and handler working?
7. Did the OneBot action and delivery receipt have the expected result?

Administrators can send `/metrics` to see runtime information, or request `GET /metrics` with the inbound token. Both show uptime, how many plugin commands were recorded, the success rate, the average duration, slow calls (over 5 seconds), errors, and the 5 plugins with the longest average duration. `GET /metrics` also has `plugins_count` and `commands_count`, the number of plugins and commands that have recorded calls. The number of loaded plugins is `plugins_loaded` in `GET /health`. Commands refused by the execution gate or timed out are not counted, and the metrics don't count all messages received or show queue lengths.

---

## Key code locations

If you know which stage has the problem, start with these files:

| Stage | File |
|---|---|
| OneBot HTTP/WS | `core/channels/onebot/server.py` |
| Converting OneBot payloads to standard events | `core/channels/onebot/codec.py` |
| Telegram | `core/channels/telegram/adapter.py` |
| Generic HTTP/WS | `core/channels/generic/adapter.py` |
| ChannelManager | `core/channels/registry.py` |
| Active WebSocket and HTTP actions | `core/channels/onebot/transport.py` |
| OneBot send order | `core/channels/onebot/adapter.py` |
| Event and message-segment models | `core/sdk/types.py`, `core/sdk/message.py` |
| MessageContext and A–G stages | `core/runtime/dispatcher.py` |
| Command catalog and matching | `core/sdk/router.py` |
| Permission and allowed-chat checks | `command_access` in `core/sdk/router.py` |
| Agent command execution | `run_command_text` in `core/runtime/dispatcher.py` |
| Session | `core/sdk/session.py` |
| Record of queued messages | `core/sdk/message.py` |
| Plugin loading and execution | `core/runtime/plugin_manager.py`, `core/runtime/plugin_execution.py`, `core/sdk/execution.py` |
| Delivery receipts | `core/sdk/delivery.py`, `core/app/delivery.py` |
| Configuration snapshot and revision | `core/runtime/config.py` (`ConfigSnapshot`), `core/app/config.py` |
| Logging and request-ID scope | `core/shared/log.py` |

---

## Next steps

- How the components work together: [architecture](02-architecture.md)
- Configuration and network limits: [configuration](06-configuration.md)
- Plugin entry points: [plugin development](03-plugin-development.md)
