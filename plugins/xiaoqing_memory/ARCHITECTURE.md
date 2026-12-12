# XiaoQing Memory 架构

## 跨通道归属

用户私聊按主身份范围读写。群聊按群范围存储。每位说话人的原始标识和主身份分别保存在 `actor.user_id` 与 `actor.person_id` 中。即时调用和系统补推都能按通道解析每位参与者。聊天插件会为已绑定成员保留收件时的主身份，延迟补写可沿用这一归属。私聊检索按说话人的主身份核对群内事件与个人笔记。

原始记录按会话和月份保存。夜间整理从可核对的原话生成笔记，再将笔记归入人物页、群页和自我页。每次聊天按身份和范围取用页面。配置与管理员命令见[使用说明](README.md)。

> [!TIP]
> 想先知道什么内容能在哪个会话使用，请看 README 的[范围和来源](README.md#范围和来源)。

## 数据流

```mermaid
flowchart TD
    subgraph Record["写入 (memory.record)"]
        C1["chat"]
        A1["agent"]
        L1["life"]
    end
    subgraph Store["xiaoqing_memory"]
        EV["事件\n只追加的原始记录"]
        NT["笔记\n带范围、来源、摘录"]
        PG["页面\n人物 / 群 / 自我页"]
        BLK["常驻块\n纯内存按预算取行"]
    end
    subgraph Recall["每轮取用 (memory.recall)"]
        C2["chat"]
        A2["agent"]
    end
    C1 --> EV
    A1 --> EV
    L1 --> NT
    EV -->|"夜间整理\n写笔记"| NT
    NT -->|"夜间整理\n并页面与核对"| PG
    PG --> BLK
    NT --> BLK
    BLK --> C2
    BLK --> A2
```

图中的 `record` 可以写事件，也可以写笔记。chat 两者都会写，agent 只写事件，life 只写笔记。

- **chat 写事件**：
  1. `xiaoqing_chat` 的后台任务把一个会话保存到磁盘后，`memory/client.py` 的 `push_pending` 找出近期历史里还没提交的消息，通过 `memory.record` 写成事件。
  2. 每条消息都有一个固定的**幂等键**，由重置代际和本地消息编号组成。再次提交相同的键时，不会写成两条。已经提交的键记在 `memory_outbox.json`。
  3. 提交失败时，消息留在本地。下一次保存聊天，或 `xiaoqing_chat.memory_sync` 在每小时 13、43 分运行时，再提交一次。
- **chat 写小青自己的话和群友的话头**：回复发出后，`life/extract.py` 从回复和聊天里找出小青说过的近况、打算、承诺和往事，以及群友还没说完的话头。承诺如果说了时间，会带 `due_at`。这些笔记和还没提交的消息一起写入。每条自我记录都引用小青自己发出的消息，记忆插件会检查。群里的近况、打算和往事可以存进 `global`，私聊里的只能留在这个私聊，由 `scopes.note_scope_for` 检查。
- **chat 写私聊反馈中的偏好**：小青主动说起账本素材后，`life/proactive.py` 可以把对方明确表达的长期偏好写成 `person.pref`。提交失败时，这次写入会留在 `memory_outbox.json`，等下一次再试。
- **agent 写事件**：任务结束时，`plugins/xiaoqing_agent/memory.py` 写一条 `task` 事件，包括原话、补充、执行的命令和结局、最终回复以及任务结局。记忆插件收到后，自动为发起人留一条 `work.task` 笔记。
- **life 写笔记**：`xiaoqing_life` 的定时检查找出游标之后的新经历、日记和查明白的事，用固定 ID 写成 `episode`、`self.diary` 和 `world.learning`。范围都是 `global`，来源分别标为网页文字或整理产出。重复提交同一个 ID 时，更新同一条笔记。
- **夜间整理**：从事件写出笔记，再更新页面、核对内容和清理旧数据。
- **取用**：
  - chat 每轮调用一次 `recall(purpose="reply")`。主动开口使用 `proactive`。
  - chat 把任务交给 agent 时，使用 `self` 取得小青自己的近况。
  - agent 开新办事会话时使用 `task`，把结果存进会话，会话期间不变。

## 模块

| 模块 | 职责 |
|---|---|
| `main.py` | 插件入口：`init` / `shutdown`、四个服务回调（`record`、`recall`、`search`、`page`）、忘掉一个范围 `forget`、定时检查 `scheduled_tick` 和 `/mem` 命令；`MemoryRuntime` 保存存储和唯一的后台整理任务 |
| `config.py` | 读取 `config.plugins.xiaoqing_memory`，超出范围的数字取边界；定义 `reasoning` 路由的参数（`declare_route_defaults`） |
| `model.py` | 事件、笔记、页面的数据结构与 JSON 转换；类型、来源、可信度、用法、状态的可选值；页面小节和字数上限 |
| `scopes.py` | 检查范围是否合法，以及谁能看见什么（`note_visible`、`event_visible`、页面行 `line_visible`，整个插件只在这里判断）；检查每个调用方能写什么、处理哪个范围（`request_scope`），以及来源里有没有网页文字 |
| `events.py` | 按范围和月份保存 JSONL 事件：追加、用幂等键去重、编号、读取时跳过坏行、按月删除 |
| `store.py` | 状态文件、按范围需要时读取的笔记和页面、每日预算和统计；清空范围，防止已忘掉的内容被写回 |
| `ops.py` | `memory.record`：追加事件，逐条检查笔记的新增、更新和结束。`/mem forget`：清空范围、删一个人、删指定笔记 |
| `recall.py` | `memory.recall`：选择各段常驻内容，排好顺序并控制字数；选择到期的事（话头和私聊里说好时间的承诺，由 `due_loop` 处理）以及小青自己的记录；按行返回自我页（`self_lines`，见“关键约定”），群聊还返回话题词 |
| `search.py` | `memory.search`：按关键词、对象和类型查找笔记、页面和事件 |
| `topics.py` | 整理群里的话题词：清理、合并同一话题（用法取更谨慎的一种）、控制保留时间和数量；回复时取最近两三天能自然提起的，主动开口时取还记着的全部 |
| `render.py` | 把页面行和笔记写成给模型看的文字，注明怎么用、是否可信和是否已经很旧 |
| `text.py` | 共用文字处理：合并多余空白、截短文字、用相邻两字重合判断相关程度 |
| `commands.py` | 根据 Core 的命令目录生成帮助，格式化状态、页面与搜索结果 |
| `consolidate/runner.py` | 安排整理的四个步骤：检查何时开始、每日预算和代际，控制提交顺序并记录统计 |
| `consolidate/extract.py` | 第一步：把事件分批写成笔记，生成提示词，检查摘录和说话人，去重并处理新说法。`person.work`、`group.work` 和同一对象的其他事实使用同一套来源检查。群聊还整理必须来自群友消息的话题词 |
| `consolidate/pages.py` | 第二步：生成页面提示词并检查结果；没有通过时按固定规则追加；去掉失去依据的行 |
| `consolidate/verify.py` | 第三步：抽取页面行、生成核对提示词，并更新页面和笔记 |
| `consolidate/prune.py` | 第四步：结束到期笔记，删除过期内容，控制每个对象的笔记数量，清理旧事件 |
| `consolidate/common.py` | 提示词版本、事件行、时间和来源编号 |

## 笔记类型

笔记记录一件可以长期使用的事。不同类型要经过不同检查，并保留不同时间：

| 类型 | 对象 | 范围 | 谁写 | 本地核对 | 过期 |
|---|---|---|---|---|---|
| `person.fact` | 某个人 | 说的地方 | 整理 | 摘录来自他本人的消息，或替他办的那件事 | 不过期。有日期的事过了那天会标出，再留 30 天后结束。长期没提起时标为“很久以前”，数量受每个对象的上限限制 |
| `person.work` | 某个人在做的事：研究方向、项目和进度、服务器和工具、合作者、要投的期刊和会议 | 说的地方 | 整理 | 同 `person.fact` | 同 `person.fact`。有截止的项目过了那天会标出，再留 30 天后结束 |
| `person.pref` | 某个人 | 整理的在办事或说话的地方，反馈得来的在私聊 | 整理；私聊反馈 | 整理的笔记引用替他办的事或他本人的话，并检查逐字摘录。反馈得来的笔记只检查人和内容，引用这个人最近一条消息（如果有），不检查逐字摘录 | 新说法会替换旧说法，数量受每个对象的上限限制 |
| `person.loop` | 某个人 | 说的地方 | 回复后整理 | 这个人最近在这里说过话，时间合理 | 约定时间过后 7 天结束，有结果时提前结束。结束后按 `superseded_keep_days` 保留 |
| `self.state` / `self.plan` / `self.story` | 小青自己 | 群里说的可以存 `global`，私聊里说的留在原范围 | 回复后整理 | 依据是小青已经发出的话 | 近况最多 12 小时，打算最多 48 小时；近况和打算结束后再留 7 天。往事保留 90–365 天，结束后按 `superseded_keep_days` 保留 |
| `self.promise` | 小青自己 | 原范围 | 回复后整理 | 同上。说好的时间必须在未来 7 天以内 | 最多 7 天。如果说好了时间，至少保留到那之后一天。结束后再留 7 天 |
| `group.fact` | 某个群 | 该群 | 整理 | 摘录来自这个群的消息，记录说话人，可信度是 `reported` | 有日期的事过了那天会标出，再留 30 天后结束。数量受每个对象的上限限制 |
| `group.work` | 这个群一起在做的事 | 该群 | 整理 | 同 `group.fact` | 同 `group.fact` |
| `work.task` | 发起人 | 办事的地方 | 保存或重试任务事件时补齐 | 供历史检索，保留结构化结局 | 默认 90 天，由 `task_note_days` 设置 |
| `episode` / `world.learning` | 小青自己 | `global` | life | 使用 life 的检查结果 | 使用 life 提供的保留时间 |
| `self.diary` | 小青自己 | `global` | life 睡前整理 | 引用经历 | 使用 life 提供的天数（目前是 56 天） |

模型写笔记时还会标出 `usage`：`normal` 可以自然提起；`tone` 只影响小青的说话方式；`avoid` 表示对方没提时不要主动说。`observed_at` 是最近一次有依据的时间。再次印证同一件事时，更新这个时间，不新增一条笔记。

检索先按会话和对象选页，再用中英文词与相邻汉字的重合度、记录时间为相关旧事排序。在线召回在本地执行。模型在整理时获得页面用途与逐字出处，程序核对说话人、摘录和笔记类型。Agent 在新办事会话首次取用长期记忆，整个会话复用该快照。

## 关键约定

### 整理与重建

- **重建页面。** `/mem rebuild` 从笔记重新写页面。页面记录写它时的 `prompt_version`，当前版本是 2。修改提示词后，可以只处理旧版本。夜间检查会在 `max_page_rewrites` 限制内，逐份重写版本较旧的页面。
- **无法读懂模型返回时重试。** 第一步由 `runner.extract_scope` 处理。如果模型输出里没有 JSON 对象，就不前移水位，也就是这一批仍未整理。程序把 `unparsed` 存进范围状态，其中 `first_seq` 是这一批第一条事件的编号，`tries` 是连续失败次数。这个范围先停在这一批，下次再试。只有再次遇到相同的 `first_seq` 才增加次数。
  - 连续第 3 次（`_UNPARSED_TRIES`）仍读不出时，跳过这一批：水位移到它末尾，清掉 `unparsed`，继续后面的内容。统计里另记一次 `extract.abandoned`。
  - 每次读不出都记一次 `extract.unparsed`。只要能读出对象，就正常前移并清掉 `unparsed`。空对象表示没有需要记住的事，也属于正常情况。
- **模型没有写出合格页面时。** 例如引用了不存在的笔记，或内容太长，就保留旧页面。如果有还没写进页面的新笔记，程序按固定规则追加到最近一节，所以不用等下次成功整理才能使用。

### 核对和取用

- **核对出处。** 夜间整理写的笔记引用事件编号，并附逐字摘录。程序忽略全部空白后，用 `core.shared.text.quote_in` 检查。小青自己的记录则必须引用她发出的消息。其他笔记按各自类型检查，见[笔记类型](#笔记类型)。
- **页面每行都引用笔记。** 读取时，引用的笔记必须全部可见，至少一条仍有效，并且没有被撤回，这一行才显示。清理时，删掉已经没有依据的行。
- **到期的事。** `due_loop` 为说话人返回至多一件可以接着聊的事。返回格式和 `memory.search` 的话头相同，由 `loop_entry` 生成。
  - `person.loop` 按话头规则返回“顺口问”或“对方在答”。
  - 如果范围是 X 的私聊范围，并且说话人就是 X，这里仍有效、带 `data.due_at` 的 `self.promise` 也可以返回。它的 `promise` 为真，对方是 X，名字来自 `counterpart`。只返回“顺口问”。chat 把它标为已问（`data.loop = asked`）后，不再返回。
- **取用时不用等磁盘。** 除第一次加载外，`recall` 只读取内存。它把使用次数先记在内存里，等定时检查或关闭时再保存。
- **自我页不重复网上经历。** `recall` 返回自我页时，还按行给出 `self_lines`：
  - `life_keys` 是这行引用的网上内容在 xiaoqing_life 里的键。
  - `life_only` 表示这行是否只引用网上内容。

  `life.turn_context` 返回细节时，也给出 `shown_keys`。`memory/client.py` 比较两边的键。一行 `life_only` 为真，并且至少有一个键相同，就先不放这一行，细节以 life 为准。自我页的一行可能概括几条经历，只要其中一条已经给出，就不放整行。有其他依据的行和一句话简介仍然保留。

### 同时写入和清空

- **按顺序写入。** 同一范围的 `memory.record` 写入使用 `write:<范围>` 异步锁，一次只处理一个。整理使用 `consolidate:<范围>` 锁，同一范围不会有两次整理同时进行。
- **用代际认出旧结果。** 清空范围时，代际加一。整理开始时记住当时的代际，提交前再次检查。如果中途清空过，就丢掉这次结果。
  - 清空后，`state.json` 仍保留这个范围的代际和编号。如果把它们也删掉，代际会回到 0，第一次清空前开始的整理就可能误以为范围没有变过。
  - chat 提交消息的幂等键也带有重置代际，所以重置后的新消息可以正常写入。
- **删除时连备份一起处理。** 删除笔记（`remove_notes`）或页面（`drop_pages`）、去掉页面行（`scrub_pages`）、忘掉一个人或清空范围时，都使用 `write_with_backup`，让主文件和 `.bak` 变成同一份。清空范围时，`global` 的笔记、页面和状态文件也会完整重写，即使其中没有这个范围的内容。这样，普通写入以前留下的 `.bak` 不会保留被删内容。

### 忘掉的内容不能写回

删除时，可能有模型还没返回的整理，也可能有还没整理的旧消息。为避免它们把删掉的内容写回，`store.put_notes` 写入前会调用 `_from_forgotten_locked`。下面三种笔记都不能写入：

- 笔记自己已经被忘掉。
- 它准备替换的笔记 `supersedes` 已经被忘掉。处理新说法时会使用新 ID，所以也要检查被替换的旧笔记。
- 它说的是已经忘掉的人，而且依据时间不晚于忘掉的那一刻。程序使用 `observed_at`，没有时使用 `created_at`。

前两种使用进程内的临时记录 `store._forgotten`，内容是范围和笔记 ID，以及忘掉的时间。它只保留一小时，重启后也会清空。一次整理中的模型调用不会拖过这个时间。

第三种使用范围状态里的 `forgotten_subjects`，内容是人和忘掉的时间。它随 `state.json` 长期保存。他之后说的话可以正常记录，清空整个范围时也会清掉这项记录。

`put_page` 也会去掉引用已忘掉笔记的行和简介。没有剩余内容时，整页都不写。清空范围时，还会删除 `global` 中 `origin_scope` 为这个范围的自我记录，以及根据它们写出的页面行和简介。

## Core 服务与调用方

Core 的服务契约（`core/runtime/models.py`）规定了四项服务由谁提供、谁能使用：

| 服务 | 调用方 |
|---|---|
| `memory.record` | `xiaoqing_chat`、`xiaoqing_agent`、`xiaoqing_life` |
| `memory.recall` | `xiaoqing_chat`、`xiaoqing_agent` |
| `memory.search` | `xiaoqing_chat` |
| `memory.page` | `xiaoqing_companion`、`pendo`（只接受用户主体） |

清空范围不使用这四项服务。`plugin.json` 声明了入口 `main.forget(scope, context)`。有人 `/xc 重置` 时，Core 会和其他插件一起调用它（`core/app/plugin_context.py`）。没有清除时，由 Core 记录并重试。

Core 调用记忆服务时写入调用方名字、主体类型和所在范围，覆盖调用方自己填写的内容。这里的**主体**就是代表谁在调用的身份凭据。只有在 `plugin.json` 里声明的方法才可用：

| 调用方 | Core 写入的主体范围 | 可以处理哪个范围 |
|---|---|---|
| 群聊里的用户 | `g-2-qq-gq2tm` | 只能是这个范围，也可以不填 |
| 私聊里的用户 | `u-2-qq-gezdg` | 只能是这个范围，也可以不填 |
| 系统主体，例如聊天的定时任务 | 空 | 必须填写一个群或私聊范围，不能使用 `global` |
| life | 不用于判断 | 只能使用 `global`，也可以不填 |

插件通过 `context.capabilities.memory` 使用这些服务。各插件从下面的位置接入：

| 插件 | 位置 |
|---|---|
| `xiaoqing_chat` | `plugins/xiaoqing_chat/memory/client.py`（推送、取用、检索）、`task_scheduler.schedule_memory_persist`、`reply_plan.recall_for_reply`、`plugins/xiaoqing_chat/life/extract.py`、`post_reply_tasks._settle_surfaced_open_loop`、`plugins/xiaoqing_chat/life/proactive.py`、`plugins/xiaoqing_chat/life/proactive_private.py`、`agent_bridge._agent_recent_self`、`commands.handle_memory` |
| `xiaoqing_companion` | `main._status_text`（`/companion status` 的记忆页） |
| `pendo` | `plugins/pendo/web/api/xiaoqing.py`（“小青”页的记忆页） |
| `xiaoqing_agent` | `plugins/xiaoqing_agent/memory.py`；`runtime._prepare` 开新会话时取一次，存进 `Session.memory`；`runtime._run` 收尾时写 `task` 事件 |
| `xiaoqing_life` | `plugins/xiaoqing_life/memory_bridge.py`；`main.scheduled_tick` 每次检查后发布 |

## 验证

- **插件和接口**：`tests/plugins/xiaoqing_memory/`、`tests/core/test_app_plugin_capabilities.py`，以及调用方各自的 `test_*memory*` 测试。
