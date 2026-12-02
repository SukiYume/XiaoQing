# 08 - Message flow

[中文](../08-message-flow.md) | English

You send `/echo 你好` to XiaoQing in a private QQ chat, and she replies `你好`. First, the message arrives over the network and XiaoQing checks who sent it. She then finds the command, runs the plugin, and sends the reply. This chapter follows those steps and explains what changes in groups, multi-step conversations, and ordinary chat.

> [!TIP]
> Before reading this chapter, skim [Project overview](00-overview.md) for how OneBot, Core, and plugins divide work. When you want to jump from a stage to the exact source file, see [Core modules](04-core-modules.md).

Every message has its own request ID. If a reply is missing or appears twice, use that ID to follow the message through the logs and find where it stopped. These are the main INFO logs for `/echo 你好` sent through a standard HTTP event report. The time and level are left out:

```text
[3f9a1c2e] core.dispatcher: message.received user_id=123456789 text_length=8 command_prefix=true url_only=false
[3f9a1c2e] core.dispatcher: observe.skipped category=command:echo
[3f9a1c2e] core.dispatcher: command.matched plugin=echo command_name=echo args_length=2
[3f9a1c2e] plugins.echo.main: echo.accepted length=2
[3f9a1c2e] core.dispatcher: command.done
[3f9a1c2e] core.app_delivery: send.start action=send_private_msg user_id=123456789 message_length=2
[3f9a1c2e] core.onebot: send.done transport=HTTP action=send_private_msg target_id=123456789 message_length=2
```

All these lines have `[3f9a1c2e]`, so they belong to the same message. They show that XiaoQing received it, kept the command's contents out of the chat observer, found the command, let the plugin handle it, finished the command, and started sending the reply. The last line shows that OneBot confirmed it was sent.

## Flow overview

```mermaid
flowchart TD
    A["OneBot Event"] --> B["Network input &\nauthentication"]
    B --> C["Event-model\nvalidation"]
    C --> D["MessageContext"]
    D --> E["Dispatcher A-G stages"]
    E --> F["Plugin execution gate"]
    F --> G["Result normalization"]
    G --> H["OneBot Action"]
    H --> I["HTTP / WS delivery"]
    I --> J["Receipts & metrics"]
```

## 1. Network input

OneBot can send events to XiaoQing, or XiaoQing can connect to OneBot and receive them. `/echo 你好` can use either path. After that, the application processes it in the same way.

### Passive inbound

- `POST /event` receives HTTP events.
- `WebSocket /ws` receives WebSocket events and sends actions.
- Both entry points share `inbound_token`, the queue, and conversation ordering. They use the same token, share the available queue space, and keep messages from each conversation in order.

Before a standard HTTP event enters the queue, XiaoQing checks the following in order:

1. Listener generation state, to make sure this listener is accepting events
2. Bearer token
3. Content type and request body size
4. JSON format
5. OneBot event structure
6. Current token revision, in case the token changed during processing

If a check fails or there's no room in the queue, the HTTP sender gets one of these responses:

| What happened | HTTP status |
|---|---|
| The listener isn't ready or is closing | 503 |
| The token is missing, incorrect, or no longer valid | 401 |
| `Content-Type` isn't JSON | 415 |
| The request body is larger than the default 1 MiB limit | 413 |
| The JSON or event content isn't valid | 400 |
| The queue is full | 503, with `{"error": "Inbound event queue overloaded"}` in the response |

WebSocket checks the token when the connection opens, then checks each message it receives. It ignores invalid JSON. If an event's content isn't valid, it returns an error but keeps the connection open. If the queue is full, it returns the same error content as HTTP. When the token changes, connections using the old token close.

XiaoQing checks the token again just before processing a queued event. If the event used a token that is no longer valid, no plugin receives it.

### Active WebSocket

`OneBotWsClient` connects to `onebot_ws_uri`, reads event JSON, and passes it to the same application code. Its connection task reconnects after failures, switches when the configuration changes, and cleans up during shutdown. It waits longer after each failed attempt and adds a little randomness. See [Active WebSocket Client](02-architecture.md#active-websocket-client) for the timing.

## 2. Event normalization

Different OneBot implementations can use slightly different message formats. `OneBotEvent` checks common fields and turns events into one consistent format. This is an event for `/help` sent in a group:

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

`message` can be a string or a list of message segments. XiaoQing converts either one into standard segments. `core.message` then reads the text, quoted message, mentions, images, face and mface data, and other media information.

## 3. MessageContext

Dispatcher stores the information it needs in a `MessageContext`. This includes the original event and the text left after it removes the Bot's name and command prefix:

| Field | Description |
|---|---|
| `request_id` | ID used to follow the request |
| `event` | Validated OneBot event |
| `text` | Text taken from the message segments |
| `clean_text` | Text after removing the Bot's name and command prefix |
| `user_id` | Current user |
| `group_id` | Current group, or empty in private chat |
| `is_private` | Whether this is a private chat |
| `has_bot_name` | The text contains the Bot's name anywhere |
| `has_command_prefix` | The original message starts with a command prefix |
| `has_prefix` | The original message starts with a command prefix, contains the Bot's name, or mentions the Bot |
| `is_only_bot_name` | The message is only the Bot's name, or only mentions the Bot without an image |
| `is_at_me` | Whether the Bot was mentioned |
| `is_url_only` | `clean_text` is a single HTTP/HTTPS URL |
| `is_empty` | There is no text, media, or mention. Only an active session can receive this message |
| `cached_session` | A copy of the active session from stage A, used only to choose how to handle the message |

`MessageContext` doesn't store administrator permissions. When calling a plugin, Core creates the user's identity, group role, and administrator status (the principal) from the current event.

XiaoQing removes the Bot's name and command prefix in their configured order. For example, if you send `小青 /help pendo`:

```text
Input: 小青 /help pendo
After Bot-name processing: /help pendo
After command-prefix processing: help pendo
Router input: help pendo
```

She first removes the name at the start, then the command prefix, and uses `help pendo` to look for a command.

## 4. Processing gates

Stage A decides whether to keep processing a message. It continues if any of these are true:

- The message comes from a private chat.
- It starts with a command prefix.
- It contains the Bot's name.
- It mentions the Bot.
- The sender has an active session in this chat.
- `require_bot_name_in_group` is `false`, allowing ordinary group messages that don't call XiaoQing.

If the message only calls the Bot by name, XiaoQing doesn't check for an active session. She handles it as a Bot-name message instead. A message with no text, media, or mention can only go to an active session.

If a group message doesn't meet any of those conditions, its type decides what happens next:

- **Ordinary text:** If `smalltalk_provider` is `xiaoqing_chat`, it goes straight to G so the chat plugin can decide whether to reply. Other providers can observe the message, but not reply to it.
- **A URL on its own:** XiaoQing neither observes nor parses it.

This stage doesn't check whether the group is muted. In a muted group, B doesn't parse URLs and G doesn't handle smalltalk. Commands, messages that only call the Bot's name, and active sessions still work as usual.

Chat plugins also need to know what people are talking about so they can decide when to join in. After A finishes and before B starts, Dispatcher passes any message allowed for observation to the Smalltalk Provider's `observe_message()`. This includes ordinary group messages that don't call the Bot. URLs, matched commands, text with a command prefix, and messages for active sessions aren't passed to it.

## 5. Dispatcher A–G stages

Once a message passes A, Dispatcher checks each stage in order from B until it knows how to handle the message. `/echo 你好` doesn't match B, C, or D, then finds the `echo` command in E. Group messages that don't pass A but are allowed as ordinary chat go straight to G.

### A. Processing gates

This stage creates the message context and decides whether to continue. See [processing gates](#4-processing-gates) for the conditions and when the chat plugin observes the message.

### B. URL parsing

If `clean_text` is one HTTP/HTTPS URL, Dispatcher calls the URL Provider, the `url_parser` plugin. It checks the address first and blocks unsafe targets. The plugin must also use safe network interfaces when reading the page. The first check isn't enough on its own. Because URLs are handled here, they don't go to an active session even if the user has one.

### C. Bot-name response

If a message only contains the Bot's name (or mentions it without an image), Dispatcher calls the Smalltalk Provider's `call_bot_name_only()`; see [`call_bot_name_only()`](03-plugin-development.md#call_bot_name_only). This also takes priority over an active session.

If the provider isn't available or returns an error, Dispatcher uses these fallbacks:

1. If the current provider is neither `smalltalk` nor `xiaoqing_chat`, it tries `smalltalk`.
2. If there's still no reply, it uses one of Core's preset replies.

### D. Active session

If someone is in a multi-step conversation with a plugin in this chat, Dispatcher passes their message to that plugin:

```python
await plugin.handle_session(text, event, context, session)
```

Messages in the same session are processed one at a time. The plugin changes the `session` it receives, and Core saves all the changes together when `handle_session()` returns normally. Call `end_session()` to end the session. If `handle_session()` returns `None`, Dispatcher continues looking for a command.

> [!WARNING]
> Don't call `context.update_session()` from `handle_session()`. Core is already updating the session, so a second update raises `RuntimeError`.

Before making this call, Dispatcher checks access again using the [permission model](07-advanced.md#permission-model). If the session's plugin has commands, the person must still be able to use at least one of its top-level commands. If their permission was removed or this chat is no longer allowed, the session closes and XiaoQing explains why.

If someone sends `退出`, `取消`, `exit`, `quit`, or `q`, Core calls the plugin's [`close_session()`](03-plugin-development.md#close_session) to clean up its resources. Core then ends the session, and that message never reaches `handle_session()`.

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

1. Match the command and any alias.
2. Apply the parent command's permission and chat restrictions to each subcommand. A subcommand can be more restrictive, but not less.
3. Use `command_access` to check permission and where the command is being used. It checks `bot_admin` / `group_admin` first, then whether this is a private or group chat. Every command permission check in the project uses this function.
4. Use the handler from the plugin generation that matched, along with that generation's gate. During a reload, this prevents an old handler from using the new generation's gate.
5. Let that gate decide whether the command can run now.

The plugin receives the result in `context.command_invocation`.

The agent also runs commands while doing tasks. It uses `Dispatcher.run_command_text` as the person who started the task. Only the command stage runs, with the same permission and chat checks as a direct message:

- Each call has its own temporary session space, so it doesn't affect the person's existing session. If a command opens a session, the plugin's `close_session()` cleans it up before it's discarded.
- Every call has its own operation ID. Its request ID follows `original-request-ID.command.<operation-id>`.
- `DeliverySegments` and receipts returned by the command go back to the agent unchanged.

### F. Command fallback

If a message starts with a command prefix followed by a letter, but doesn't match a command, Dispatcher explains how to see the available commands. For example, using the default prefix, `/nosuch` returns:

```text
❓ 未知命令: /nosuch
💡 输入 /help 查看可用命令
```

### G. Smalltalk Provider

Ordinary messages that weren't handled earlier go to the configured `smalltalk_provider`. If that is `xiaoqing_chat`, it decides whether to join in (attention), checks how often it can reply, plans and writes its response, and then uses the reply checker to review it.

When someone directly calls XiaoQing, chat and task handling happen at the same time:

1. `xiaoqing_chat` calls `agent.handle_turn` to ask whether `xiaoqing_agent` should do something for this turn. The person's permissions determine which tools it can use.
2. While waiting for the decision, the chat plugin still prepares a reply.
3. If the agent decides this is just a conversation, XiaoQing uses that reply. If the agent takes over, she discards it. If the agent is turned off, chooses chat, or its call fails, the normal chat process continues.

Before generating a reply, the chat plugin tries to get two kinds of information. If either isn't available, it continues without it:

- It uses `memory.recall` to get memories for this turn from `xiaoqing_memory`: the speaker's page, group page, related events, what XiaoQing has been doing and remembers, and topics due for a follow-up. These come straight from memory.
- It uses `life.turn_context` to get online experiences, words, and expressions related to the topic from `xiaoqing_life`. This request has a time limit.

After the reply is confirmed as sent and the chat history is saved to disk, `memory.record` adds the message to shared memory.

If `smalltalk` or `xiaoqing_chat` isn't available or returns an error, XiaoQing doesn't reply to that ordinary message. If another provider fails, XiaoQing tries `smalltalk` first and stays quiet only if that also fails.

## 6. Router

Router builds the command catalog from manifests that passed validation. Each command and subcommand in the catalog includes:

- Stable code
- Main name and aliases
- Usage and help
- Permission
- Allowed chats
- Correct and incorrect examples
- Direct children, the next level of subcommands

At startup and when plugins reload, Router checks whether different commands use the same top-level trigger at the same priority. If they do, it doesn't activate the new command and records the problem in the logs.

Once activated, a plugin's command catalog can't be changed directly. `/help`, JSON exports, permission checks, and plugin calls all use the same catalog, so the help people see matches the permissions Core checks.

## 7. Session path

A session remembers where someone is in a multi-step conversation. Sessions for the same person in private chat and in different groups are stored separately. They use these keys:

```text
Private: (user_id, None)
Group: (user_id, group_id)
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

In `handle()` or a background task, use `get_session()` to read the session. It returns a separate copy, so changing the copy alone doesn't save anything. To make changes, use `update_session(callback)`, which handles updates to the same session one at a time.

Changes made in either `handle_session()` or `update_session(callback)` are saved together when it finishes normally. If it fails or is cancelled, the unfinished changes aren't saved.

Only one plugin owns each session. Dispatcher uses the plugin name to choose `handle_session()`, then uses the user and session keys to keep people's data separate.

## 8. Plugin execution

Commands, sessions, smalltalk, URLs, scheduled tasks, and declared plugin services all use the plugin's execution gate. It checks that the generation is still available, then applies queue, concurrency, and time limits:

```mermaid
flowchart TD
    A["Plugin generation\nauthorization"] --> B["admission queue"]
    B --> C["concurrency gate"]
    C --> D["timeout / circuit"]
    D --> E["handler"]
    E --> F["result normalization"]
    F --> G["generation release"]
```

The admission queue holds calls waiting to run. The concurrency gate limits how many run at once. The timeout / circuit policy checks the total time limit and whether calls to the plugin should pause. When a call finishes, the gate frees its slot. If another call is waiting, it can start.

A `parallel` plugin can run as many calls as configured, while a `sequential` plugin runs one at a time. `run_sync()` runs synchronous functions in shared worker threads with separate concurrency and queue limits. See [execution limits](02-architecture.md#execution-limits) for defaults and what happens after a timeout.

When a plugin can't handle a command, Core explains why and includes the request ID for that message:

| What happened | Command reply |
|---|---|
| The queue is full | `⚠️ 插件繁忙，请稍后重试（request_id：…）` |
| Waiting and running took longer than the total time limit | `⚠️ 插件执行超时，请稍后重试（request_id：…）` |
| The plugin is paused after repeated failures, or work that timed out hasn't stopped | `⚠️ 插件当前不可用，请稍后重试（request_id：…）` |
| The plugin is reloading or unloaded, or this generation is no longer active | `⚠️ 插件正在重载或已卸载，请稍后重试（request_id：…）` |

For active sessions, these messages say `会话插件` instead of `插件`. URL parsing doesn't send them, but logs the reason. Ordinary chat follows the fallback rules in G and doesn't send these status messages either.

If a plugin doesn't handle an ordinary exception, the command returns an error with the request ID. You can find the matching `public_error` in the logs. A session returns the error and tries to close itself.

## 9. Return-value normalization

When a plugin finishes, it returns its reply to Core as one of these values:

- A string
- A list of OneBot message segments
- `DeliverySegments` with a delivery receipt
- An empty result

Core turns strings into text segments, then creates an action that sends the segments to the current user or group. Nothing is sent for an empty result. If text is longer than 3000 characters, Core splits it into several messages with a 0.3-second wait between them. Images, audio, and other segments stay in their original order in nearby messages.

Plugins can't return a list of OneBot actions directly. Use `context.send_action()` to send an action. Plugins are also responsible for checking where images, files, and audio come from and how large they are. Core only checks the structure of message segments.

## 10. Outbound delivery

`你好` is now a `send_private_msg` action. How it's sent depends on how the original message arrived:

- **Standard HTTP event reports and events from active WebSocket** use Core's shared delivery layer.
- **Inbound WebSocket events** send their reply back through the same connection.
- **Action-list responses** go to HTTP clients that sent `X-XiaoQing-Response-Mode: actions`. The client then carries out the actions.

The shared delivery layer tries these options in order:

1. Use a connected, trusted active WebSocket.
2. Use connected inbound WebSockets. If there are several connections, it sends to all of them. If any write succeeds, the message counts as sent.
3. Use trusted HTTP actions.

It tries the next option only after a definite failure. If it can't tell whether the message was sent, it stops to avoid sending it twice.

### HTTP action

`OneBotHttpSender` sends OneBot actions to `onebot_http_base`. If `onebot_token` isn't empty, it uses the token for Bearer authentication.

Replies to standard HTTP events also go through this shared layer. The event response is `{}` only after every reply is confirmed. If sending fails or its result is unknown, the response is 500.

If a development client sets `X-XiaoQing-Response-Mode: actions`, it receives an action list and must carry out those actions. The Bearer token for HTTP event reports is configured separately from the credentials for OneBot's action API.

### WebSocket action

Both active and inbound WebSockets can send actions, but they confirm delivery differently. An active WebSocket waits for OneBot to return the same `echo` ID. An inbound WebSocket counts a message as sent once the data has been written to the connection.

When sending to all inbound WebSocket connections, `inbound_ws_max_workers` limits how many writes happen at once. Each connection has up to `inbound_ws_broadcast_timeout_seconds` seconds. Connections that time out or fail are closed. If no write succeeds and at least one connection times out, the result is unknown. XiaoQing doesn't resend the message through HTTP.

> [!NOTE]
> `send.start` in the logs only means Core is about to send a message. When OneBot accepts a message sent through active WebSocket or HTTP actions, the logs show `send.done`. If OneBot rejects it, they show `send.rejected`. Success through an inbound WebSocket only means the data was written to the connection. In action-list mode, it only means the response was written to the client. The other side must carry out the action before QQ sends the message.

### Outbound observation

Other plugins can send notifications as XiaoQing. The chat plugin needs to see them so it can understand later replies.

When a plugin sends a private or group message through `context.send_action()`, or a scheduled task sends one, Core calls the provider of `core.observe_outgoing_action` (currently `xiaoqing_chat`) after the shared delivery layer confirms success. It doesn't call this service for a reply returned directly by a plugin.

`xiaoqing_chat` already records its own replies when their receipts commit, so it skips them here. Actions with `SENSITIVE_ACTION_KEY`, such as Pendo login codes, aren't sent to the observer. This marker is removed before the action reaches the network.

### Receipts

Suppose a plugin sends a reminder and must wait until it's really sent before marking it complete. It can put the callbacks that update its state in a `DeliveryReceipt`. Core then passes the actual result to that receipt:

| Delivery result | Callback | How a plugin can use it |
|---|---|---|
| Everything was confirmed | Commit | Save that the reminder, task, or notification is complete |
| Any part definitely failed | Rollback | Undo the reserved state |
| There's no way to tell whether it was sent | Unknown | Record an unknown result instead of risking a duplicate |

Waiting for confirmation before committing state is called commit-after-ack. One receipt tracks every physical action needed for a single reply. If a long reply is split into several messages, Core records the message ID of each confirmed part before recording its delivery result. Once everything is confirmed, the commit callback can read every ID from `message_ids`. `xiaoqing_chat` uses these IDs to match what XiaoQing said to the real messages. If someone quotes any part, it can find the original reply.

During an event, the action sink stores actions temporarily and leaves their receipts pending until they're actually sent. If `send_with_receipt` sees that an action has only been stored, it doesn't confirm the receipt. Plugin helpers and network delivery share the same receipt, so a split message isn't counted as successful more than once.

When active WebSocket connects, it can send an online notification while still receiving messages. The receiving loop handles the notification's `echo` receipt. When the connection closes, Core cancels unfinished notifications and handles any requests still waiting for a response.

## 11. Concurrency and ordering

If you send two commands in a row, XiaoQing handles them one at a time in the same private chat or group. Messages from other users or groups can be processed at the same time.

### Inbound admission

HTTP and WebSocket share one scheduler:

- Messages from the same person in private chat are handled in the order they were accepted.
- Messages from the same person in the same group are also handled in order.
- Different conversations can be processed at the same time.
- `inbound_ws_max_workers` can be `1..128` and limits how many messages are processed at once.
- `ws_queue_size` can be `1..10000` and limits how many messages wait (the backlog).
- The total capacity is the number of workers plus the backlog. This covers both running and waiting messages, and HTTP and WebSocket share it.

Both entry points add a message event to `InboundBacklog` when it enters the queue and remove it when processing starts. Entries are separated by conversation and sender. They only provide information and don't affect message order. After 60 seconds, an entry no longer counts as waiting. A plugin that declares the `inbound_backlog` capability can check which messages are still queued from the same person while it handles one.

### Active WebSocket queues

Active WebSocket also has separate queues for each user and group. Each queue holds up to `ws_queue_size` messages, and up to 100 events can be processed at once across all queues. This doesn't share queue space with inbound, even though both use `ws_queue_size`. If a queue is full, XiaoQing removes its oldest event, adds the new one, and logs `ws.queue.full`.

### Duplicate messages

The same message may arrive through more than one entry point. If the Bot account, chat, sender, and message ID all match, XiaoQing processes only the first copy received within 5 minutes. Later copies are logged as `inbound.drop.duplicate`. Core remembers up to 10000 messages and removes the oldest first. If there are many messages, duplicates may be checked for less than 5 minutes.

### Dispatcher

`max_concurrency` limits how many messages Dispatcher processes at once. The default is 5. When there are no free slots, accepted messages wait instead of being discarded immediately.

### Plugins

`plugin_execution` also limits each plugin's queue, concurrent calls, total time, circuit-breaker pause, and synchronous tasks. See [execution limits](02-architecture.md#execution-limits) for details.

### Configuration changes

Listeners, tokens, administrator status, and plugin contexts update by revision. XiaoQing checks authorization again just before processing a queued message, so messages that are no longer authorized don't run.

## 12. Mute semantics

In a group, use `/闭嘴` to pause ordinary replies. If you don't choose how long, it defaults to 10 minutes. Use `/说话` to resume them right away. Run `/help 闭嘴` to see who can use the command and how to specify a time.

Muting stops ordinary replies and automatic URL parsing in that group. Mentioning XiaoQing doesn't turn ordinary replies back on. Administrator commands, plugin commands the user has permission to run, messages that only call the Bot's name, and active sessions still follow their own rules. The mute setting is only kept in memory, so it's cleared when XiaoQing restarts.

Plugins can call `context.get_mute_remaining(group_id)` to see how many minutes are left.

## 13. Observation and troubleshooting

Find the message with the problem, then copy its request ID from the second set of brackets in `logs/xiaoqing.log`, such as `[3f9a1c2e]`. Search for that ID to follow the message from when it arrived through plugin handling and its delivery receipt.

Where the request ID is created depends on how the message arrived:

- **Active WebSocket:** when the client receives an event.
- **HTTP inbound:** for each `POST /event` request.
- **WebSocket inbound:** for each event frame.

Keep these special cases in mind:

- `ws.handler.failed` / `ws.handler.fatal` mean an active WebSocket event couldn't be handled. `ws.queue.full` uses the request ID of the oldest event that was removed, not the event that was just added.
- An inbound result might return after its event was cancelled, be discarded, or be interrupted by shutdown. If it couldn't be sent, its receipt rollback is logged under the original event's ID.
- An active WebSocket drainer handles several events from the same sender, and an inbound worker can handle different events. Neither has its own fixed ID. Each event still keeps its own ID.
- When a command runs on someone's behalf, `.command.<operation-id>` is added to the request ID from the turn that started it. Each scheduled task run gets a new ID. Log lines that don't belong to a request show `-`.

The two entry points write different logs when something arrives:

- Active WebSocket writes a DEBUG `ws.event.received` (`core.onebot`) entry for every event. Responses to actions aren't included.
- HTTP inbound writes an `inbound.http.access` (`core.server`) entry for every request. It shows the `method` (a standard method, or `OTHER`), `status`, `route` (the matching route template, omitted if none matched), and `elapsed_s`. It uses DEBUG for status codes below 400 and WARNING for 400 and above. `POST /event` includes the event's request ID, while other routes show `-`. It doesn't log the request path, query string, headers, User-Agent, or peer address, and it doesn't use aiohttp's own access log.

To see the DEBUG entries, add `{"core.onebot": "DEBUG", "core.server": "DEBUG"}` to `logging.levels`, then restart the process. Check these steps in order:

1. Did the message arrive through inbound or the active WebSocket?
2. Did it pass the token and event-model checks?
3. Did `MessageContext` meet the conditions to continue?
4. Which Dispatcher stage did it reach?
5. Which command code did Router find, and did the permission check pass?
6. Are the plugin generation, queue, and handler working?
7. Did the OneBot action and delivery receipt have the expected result?

Administrators can send `/metrics` to see runtime information, or request `GET /metrics` with the inbound token. It shows how many plugin commands were recorded, their duration, slow calls, errors, cancellations, and success rate. It also shows uptime and the 5 plugins with the longest average duration. It doesn't count all messages received or show queue lengths.

## Key code locations

If you know which stage has the problem, start with these files:

| Stage | File |
|---|---|
| Inbound HTTP/WS | `core/server.py` |
| Active WebSocket and HTTP actions | `core/onebot.py` |
| Event and message-segment models | `core/models.py`, `core/message.py` |
| MessageContext and A–G stages | `core/dispatcher.py` |
| Command catalog and matching | `core/router.py` |
| Permission and allowed-chat checks | `command_access` in `core/router.py` |
| Agent command execution | `run_command_text` in `core/dispatcher.py` |
| Session | `core/session.py` |
| Record of queued messages | `core/inbound_backlog.py` |
| Plugin generations and execution | `core/plugin_generation.py`, `core/plugin_runtime.py`, `core/plugin_execution.py` |
| Delivery receipts | `core/delivery.py`, `core/app_delivery.py` |
| Configuration revision | `core/config.py`, `core/app_config_apply.py` |
| Logging and request-ID scope | `core/log.py` |

## Next steps

- How the components work together: [architecture](02-architecture.md)
- Configuration and network limits: [configuration](06-configuration.md)
- Plugin entry points: [plugin development](03-plugin-development.md)
