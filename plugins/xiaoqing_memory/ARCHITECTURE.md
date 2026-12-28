# XiaoQing Memory 架构

`xiaoqing_memory` 是小青的长期记忆，由 Core 加载。聊天、办事和网上生活通过 Core 的 `memory.*` 服务把记录交给它，它把原始记录整理成笔记和页面，每轮回复前再按字数预算取出几行。本文面向维护者，说明数据流、模块、笔记类型和关键约定；配置、命令和范围规则见[使用说明](README.md)。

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
  2. 每条消息都有一个固定的**幂等键** `chat:<通道>:<event_id>`，`event_id` 是消息存进聊天记录时取的随机编号。再次提交相同的键时，不会写成两条。已经提交的键按会话和重置代际记在 `memory_outbox.json`。
  3. 提交失败时，消息留在本地。下一次保存聊天，或定时同步 `xiaoqing_chat.memory_sync` 运行时（时间见[聊天插件的后台定时任务](../xiaoqing_chat/README.md#后台定时任务)），再提交一次。
- **chat 写小青自己的话和群友的话头**：回复发出后，`life/extract.py` 从回复和聊天里找出小青说过的近况、打算、承诺和往事，以及群友提到的、有时间点的事。承诺如果说了时间，会带 `due_at`。抽取时也拿到对话里这几个人已有的话头和各自的时间（按主账号标识对上），同一件事改了时间时用 `update` 改原来那条，记忆插件按新时间重算保留期限，问起的进度从头算。私聊里看得到的他在群里提过的话头只给模型对照，不在私聊里改。时间还没到时聊到一件事，不记为问过。这些笔记和还没提交的消息一起写入。每条自我记录都引用小青自己发出的消息，记忆插件会检查。群里的近况、打算和往事可以存进 `global`，私聊里的只能留在这个私聊，由 `scopes.note_scope_for` 检查。
- **agent 写事件**。一轮办事执行过命令或工具时，`plugins/xiaoqing_agent/memory.py` 在结束时写一条 `task` 事件。`text` 保存原话、补充、执行的命令和结局、最终回复摘要以及任务结局，供历史检索。`refs.request` 单独保存发起人的原话和本人补充，整理、核对和召回未整理事件通过 `Event.speaker_text` 取这段原话。`refs.result` 是办理结果：任务结局和执行过的插件命令，不含工具回报和小青的回复；整理把它附在请求后面给模型看，不能当出处。记忆插件还会为发起人留一条 `work.task` 笔记。任务里执行过带凭据的命令时，agent 另用 `redact` 把这个会话已有记录里的凭据隐去。
- **life 写笔记**：`xiaoqing_life` 的定时检查找出游标之后的新经历、日记和查明白的事，用固定 ID 写成 `episode`、`self.diary` 和 `world.learning`。范围都是 `global`，来源分别标为网页文字或整理产出。重复提交同一个 ID 时，更新同一条笔记。
- **夜间整理**：从事件写出笔记，再更新页面、核对内容和清理旧数据。
- **取用**：
  - chat 每轮调用一次 `recall(purpose="reply")`，群聊时在 `others` 里带上这段对话里的其他人。主动开口使用 `proactive`。带着取用内容的话发出后，用 `record` 的 `use` 操作给用到的笔记记一次使用。
  - chat 把任务交给 agent 时，使用 `self` 取得小青自己的近况。
  - agent 开新办事会话时使用 `task`，把结果存进会话，会话期间不变。

## 跨通道归属

一个人可以有多个账号，用 `/link` 绑定后共用一个主账号地址（`person_id`）。记忆按下面几处保证同一个人的记录落在一起：

- **主体的范围**：Core 签发的 `PluginPrincipal` 同时带 `scope` 和 `conversation_scope`。私聊时，`scope` 是主账号的私聊范围，`conversation_scope` 是这条消息实际所在的会话；群聊时两者都是群范围。插件只读 `context.principal.scope`，所以副账号的私聊和主账号的私聊使用同一个范围。
- **事件里的说话人**：`events.clean_event` 把 `actor.user_id`（来源通道里的原始标识）和 `actor.person_id`（主账号地址）一起保存。群聊里用户自己的消息按 `person_id` 记，同一个人在不同通道说的话归在一起。聊天插件为已绑定成员保留收件时的主账号地址，延迟补写时沿用它。
- **私聊读取群里的事**：`scopes.note_visible` 按笔记的 `data.person_id` 判断一条群笔记是不是关于这位读者本人，所以他在任一通道的群里亲口说的事都能带进他的私聊。
- **对话里的其他人**：`recall` 把 `others` 里的用户标识和说话人一样用 `model.actor_id` 换成主账号地址，再找他们在这个群的页面；名字只用来显示。
- **绑定时搬家**：`plugin.json` 的 `owner_data` 指向 `main.migrate_owner`，由 `MemoryStore.migrate_owner` 执行。副账号私聊范围的事件（重新编号）、笔记和页面并入主账号的私聊范围，笔记里的出处跟着改成新编号；出处的原话已经过了保留期的，也在主账号私聊里占一个编号，照样查不到原文，不会指到那里的别的消息；各群里属于副账号的说话人、笔记对象和页面对象改成主账号。涉及的范围代际加一，进行中的整理不会写回。两边出现编号相同但内容不同的笔记时，这次合并整体失败，双方记录都保留。
- **清空**：`/xc reset` 时 Core 调用 `forget`，见[服务与调用方](#服务与调用方)。

## 模块

| 模块 | 职责 |
|---|---|
| `main.py` | 插件入口：`init` / `shutdown`、四个服务回调（`record`、`recall`、`search`、`page`）、忘掉一个范围 `forget`、绑定账号时的 `migrate_owner`、定时检查 `scheduled_tick` 和 `/mem` 命令；`MemoryRuntime` 保存存储和唯一的后台整理任务 |
| `config.py` | 读取 `config.plugins.xiaoqing_memory`，超出范围的数字取边界；定义 `reasoning` 路由的参数（`declare_route_defaults`） |
| `model.py` | 事件、笔记、页面的数据结构与 JSON 转换；类型、来源、可信度、用法、状态的可选值；页面小节、字数上限和小节的取舍顺序（`PRIORITY`）；一条笔记还能不能支持页面上的一行（`supported`） |
| `scopes.py` | 检查范围是否合法，以及谁能看见什么（`note_visible`、`event_visible`、页面行 `line_visible`，整个插件只在这里判断）；检查每个调用方能写什么、处理哪个范围（`request_scope`），以及来源里有没有网页文字（`web_free`） |
| `events.py` | 按范围和月份保存 JSONL 事件：追加、用幂等键去重、编号、读取时跳过坏行、按月删除；隐去指定内容时整月重写 |
| `store.py` | 状态文件、按范围需要时读取的笔记和页面、每日预算和统计；清空范围，防止已忘掉的内容被写回；隐去一个范围里已存下的内容；绑定账号时搬家 |
| `ops.py` | `memory.record`：追加事件，逐条检查笔记的新增、更新和结束，给取用过的笔记记一次使用（`use`），隐去指定内容（`redact`）。`/mem forget`：删一个人、删指定笔记 |
| `recall.py` | `memory.recall`：选择各段常驻内容，排好顺序并控制字数；说话人一块里列出他提过、日子还没到的事；选择到期的事（话头和私聊里说好时间的承诺，由 `due_loop` 处理）以及小青自己的记录；按行返回自我页（`self_lines`，见“关键约定”），群聊还返回对话里其他人的简短页面和话题词 |
| `search.py` | `memory.search`：按关键词和类型查找笔记、页面和事件 |
| `topics.py` | 整理群里的话题词：清理、合并同一话题（用法取更谨慎的一种）、控制保留时间和数量；回复时取最近两三天能自然提起的，主动开口时取还记着的全部 |
| `render.py` | 把页面行和笔记写成给模型看的文字，注明怎么用、是否可信和是否已经很旧；把时刻写成配置时区里的哪一天 |
| `text.py` | 共用文字处理：合并多余空白、截短文字、用相邻两字重合判断相关程度 |
| `commands.py` | 根据 Core 的命令目录生成帮助，格式化状态、统计、页面和出处；`/mem search` 的结果在 `main.py` 里拼 |
| `consolidate/runner.py` | 安排整理的四个步骤：检查何时开始、每日预算和代际，控制提交顺序并记录统计 |
| `consolidate/extract.py` | 第一步：把事件分批写成笔记，生成提示词，检查摘录和说话人，去重并处理新说法和新用法。`person.work`、`group.work` 和同一对象的其他事实使用同一套来源检查。群聊还整理必须来自群友消息的话题词 |
| `consolidate/pages.py` | 第二步：生成页面提示词并检查结果，超出字数上限时删行（`fit_page`）；没有通过时按固定规则追加；去掉失去依据的行 |
| `consolidate/verify.py` | 第三步：抽取页面行、生成核对提示词，并更新页面和笔记 |
| `consolidate/prune.py` | 第四步：结束到期笔记，删除过期内容，控制每个对象的笔记数量，清理旧事件 |
| `consolidate/common.py` | 提示词版本 `PROMPT_VERSION`、事件行、时间和来源编号 |

## 笔记类型

笔记记录一件可以长期使用的事。不同类型要经过不同检查，并保留不同时间：

| 类型 | 对象 | 范围 | 谁写 | 本地核对 | 过期 |
|---|---|---|---|---|---|
| `person.fact` | 某个人 | 说的地方 | 整理 | 摘录来自本人的消息或办事请求 | 不过期。有日期的事过了那天会标出，再留 30 天后结束。长期没提起时标为“很久以前”，数量受每个对象的上限限制 |
| `person.work` | 某个人在做的事：研究方向、项目和进度、服务器和工具、合作者、要投的期刊和会议 | 说的地方 | 整理 | 同 `person.fact` | 同 `person.fact`。有截止的项目过了那天会标出，再留 30 天后结束 |
| `person.pref` | 某个人 | 说的地方或办事的地方 | 整理 | 同 `person.fact` | 新说法会替换旧说法，数量受每个对象的上限限制 |
| `person.loop` | 某个人 | 说的地方 | 回复后整理 | 这个人最近在这里说过话，约定时间在两天前到 60 天后之间；改时间时同样检查 | 约定时间过后 7 天结束，改了时间就按新时间算，有结果时提前结束。结束后按 `superseded_keep_days` 保留 |
| `self.state` / `self.plan` / `self.story` | 小青自己 | 群里说的可以存 `global`，私聊里说的留在原范围 | 回复后整理 | 依据是小青已经发出的话 | 近况最多 12 小时，打算最多 48 小时；近况和打算结束后再留 7 天。往事保留 90–365 天，结束后按 `superseded_keep_days` 保留，最多 30 条 |
| `self.promise` | 小青自己 | 原范围 | 回复后整理 | 同上。说好的时间必须在未来 7 天以内 | 最多 7 天。如果说好了时间，至少保留到那之后一天。结束后再留 7 天 |
| `group.fact` | 某个群 | 该群 | 整理 | 摘录来自这个群的消息，记录说话人，可信度是 `reported` | 有日期的事过了那天会标出，再留 30 天后结束。数量受每个对象的上限限制 |
| `group.work` | 这个群一起在做的事 | 该群 | 整理 | 同 `group.fact` | 同 `group.fact` |
| `work.task` | 发起人 | 办事的地方 | 保存或重试任务事件时补齐（只有真正办了事的一轮有任务事件） | 供历史检索，保留结构化结局 | 默认 90 天，由 `task_note_days` 设置。没办完的任务只在提出后 7 天内（`OPEN_TASK_DAYS`）能写在页面上 |
| `episode` / `world.learning` | 小青自己 | `global` | life | 使用 life 的检查结果 | 保留天数由 life 的 `episode_keep_days` / `learning_keep_days` 给出（夹在 1–730 天内），同时分别最多 300 条和 200 条 |
| `self.diary` | 小青自己 | `global` | life 睡前整理 | 引用经历 | 56 天，最多 60 条 |

模型写笔记时还会标出 `usage`：`normal` 可以自然提起；`tone` 只影响小青的说话方式；`avoid` 表示对方没提时不要主动说。说法变了或对方不想再被提起时，`changed` 可以把用法改得更谨慎，不会放松；没给用法就沿用原来的。出处只能是本人的发言或办事请求，所以 `avoid` 一定出自这个人自己说的话，写下的笔记来源都是本人原话。`observed_at` 是最近一次有依据的时间。再次印证同一件事时，更新这个时间，不新增一条笔记。

## 取用与检索

文字相关度只用本地计算：英文和数字取整词，汉字取相邻两字（去掉“自己”“这个”等太常见的两字），再数查询和文字的重合个数。所有取用都先过 `scopes` 的可见性，再排序。

- **`memory.recall`**：`reply` 给五块（自我页、说话人、群、对话里的其他人、相关旧事）；`task` 给说话人、群和答应过的事；私聊里这两种还由 `main.py` 附上 Pendo 的当前安排（`agenda`）。`proactive` 和 `self` 的内容见 README 的[取用](README.md#取用)。每块按字数预算整行取舍。
  - 说话人一块先放简介和他提过、日子还没到的话头（`person.loop`；和页面上带日子的行或别的话头相邻两字重合一半以上算同一件事，按 `observed_at` 留说得晚的，不带日子的行、简介和别主动提的行不动），再按 `model.PRIORITY` 的小节顺序放页面上的行，聊天和办事是同一个顺序，最后是刚记下的，从新到旧；刚记下的里面他要求别主动提的，排在“别主动提”的行后面。
  - 对话里的其他人只在群聊的 `reply` 里给，在相关旧事之前选，给过的笔记不在相关旧事里再给。
  - 群页和相关旧事按与这句话的重合排。取用记录（次数和最近一次取用的时间）只决定核对和清理的先后，不影响排序。
- **相关旧事**：笔记至少重合 2 个才入选，名字出现在话里的人加 10 分；说话人自己的笔记只要没在前面几块里给过，也在这里找，私聊里读到的他在群里说的笔记注明“在群里说的”（`recall.said_elsewhere`）。还没整理的原始记录要重合 3 个以上，只看 30 天内、当前会话可见的，并跳过已经出现在最近聊天里的。
- **`memory.search`**：重合不到 1 个的笔记不返回，近 3 天的加 1 分，30 天内的加 0.5 分；页面行重合至少 2 个才返回；`include_events` 为真时再查事件，重合至少 2 个。不给 `query` 时按创建时间列出符合 `kinds` 的笔记，聊天用这种方式取小青自己的记录和未完话头。一次最多返回 50 条，默认 10 条。
- **新办事会话**：agent 在新会话开始时取一次，结果存进 `Session.memory`，整个会话复用，系统提示保持不变。

## 关键约定

### 整理与重建

- **页面的提示词版本。** 只有页面带 `prompt_version`，笔记不带。模型写成的页面记下 `consolidate/common.py` 的 `PROMPT_VERSION`（当前是 3）；确定性追加过、去掉过失效行，或者核对删掉的行里还有没撤回的笔记时，页面记为 0，这些笔记要重新写进页面。`pages.pending_subjects` 和 `self_pending` 把版本号低于当前值的页面当成待重写，夜间检查在 `max_page_rewrites` 限制内逐份重写它们。改了提示词后，把 `PROMPT_VERSION` 加一，各页面会按这个顺序逐步换成新提示词写的版本；`/mem rebuild` 则一次重写整个范围，不受每日预算限制。
- **无法读懂模型返回时重试。** 第一步由 `runner.extract_scope` 处理。如果模型输出里没有 JSON 对象，就不前移水位，也就是这一批仍未整理。程序把 `unparsed` 存进范围状态，其中 `first_seq` 是这一批第一条事件的编号，`tries` 是连续失败次数。这个范围先停在这一批，下次再试。只有再次遇到相同的 `first_seq` 才增加次数。
  - 连续第 3 次（`_UNPARSED_TRIES`）仍读不出时，跳过这一批：水位移到它末尾，清掉 `unparsed`，继续后面的内容。统计里另记一次 `extract.abandoned`。
  - 每次读不出都记一次 `extract.unparsed`。只要能读出对象，就正常前移并清掉 `unparsed`。空对象表示没有需要记住的事，也属于正常情况。
- **模型没有写出合格页面时。** 例如引用了不存在的笔记，就保留旧页面。还没写进页面的新笔记由 `pages.append_fallback` 按类别追加：办事记录进“和你之间”，要避开的进“别主动提”，往事进“讲过的往事”，其余进“最近在忙”（自我页是“最近在做的”），所以不用等下次成功整理才能使用。
- **模型写的页面超出字数上限时。** `pages.fit_page` 按 `model.PRIORITY` 从排在后面的小节删起，同一小节里先删依据的 `observed_at` 最早的行，删到放得下为止，简介不动。被删掉的行引用的笔记还在，人物和群的笔记（办事记录除外）在聊到相关的事时由相关旧事给出。确定性追加只用页面剩下的字数，不挤掉已经整理好的行。

### 核对和取用

- **核对出处。** 夜间整理写的笔记引用事件编号，并附逐字摘录。程序忽略全部空白后，用 `core.shared.text.quote_in` 检查。小青自己的记录则必须引用她发出的消息。其他笔记按各自类型检查，见[笔记类型](#笔记类型)。
- **页面每行都引用笔记。** 读取时，引用的笔记必须全部可见、全部仍有效，这一行才显示。清理时，删掉已经没有依据的行。
- **有时间点的事。** 规则见 README 的[有时间点的事](README.md#取用)。
  - 日子还没到的 `person.loop` 由 `_person_block` 列进说话人一块，带 `render.day_text` 写的日期；私聊里读到的群里的话头注明“在群里说的”，可见性仍由 `scopes.note_visible` 判断。
  - `due_loop` 为说话人返回至多一件可以接着聊的事，只看本范围的笔记。返回格式和 `memory.search` 的话头相同，由 `loop_entry` 生成，带着记下它的范围。`person.loop` 按话头规则返回“顺口问”或“对方在答”。
  - 私聊里带 `data.due_at` 的 `self.promise` 也走 `due_loop`：`promise` 为真，对方的名字来自 `counterpart`；chat 把它标为已问（`data.loop = asked`）后不再返回。
- **取用只读，也不用等磁盘。** 除第一次加载外，`recall` 从内存读取笔记和页面，不改任何记录。调用方用 `use` 操作报上来的使用次数先记在内存里，等定时检查或关闭时再保存。
- **自我页不重复网上经历。** `recall` 返回自我页时，还按行给出 `self_lines`：
  - `life_keys` 是这行引用的网上内容在 xiaoqing_life 里的键。
  - `life_only` 表示这行是否只引用网上内容。

  `life.turn_context` 返回细节时，也给出 `shown_keys`。`memory/client.py` 比较两边的键。一行 `life_only` 为真，并且至少有一个键相同，就先不放这一行，细节以 life 为准。自我页的一行可能概括几条经历，只要其中一条已经给出，就不放整行。有其他依据的行和一句话简介仍然保留。

### 同时写入和清空

- **按顺序写入。** 同一范围的 `memory.record` 写入使用 `write:<范围>` 异步锁，一次只处理一个。整理使用 `consolidate:<范围>` 锁，同一范围不会有两次整理同时进行。
- **用代际认出旧结果。** 清空范围时，代际加一。整理开始时记住当时的代际，提交前再次检查。如果中途清空过，就丢掉这次结果。
  - 清空后，`state.json` 仍保留这个范围的代际和编号。如果把它们也删掉，代际会回到 0，第一次清空前开始的整理就可能误以为范围没有变过。
  - chat 提交消息的幂等键是每条消息自己的编号，重置后的新消息是新键，照常写入。
- **只有一份文件。** 笔记、页面和状态文件用 `write_json` 原子写入，不另存副本，所以删掉笔记、页面，忘掉一个人或清空范围之后，被删内容不会留在别的文件里。
- **隐去内容。** `redact` 和同一次请求的写入在同一把 `write:<范围>` 锁里完成：`MemoryStore.redact` 依次改写事件（`EventLog.redact` 把有改动的月份文件整份重写，先写临时文件再替换）、笔记的文字、摘录和附加字段、页面的简介和各行，替换用 `core.shared.text.redact`。整理正在等模型返回时，提交前会发现这一批事件已经变了（`runner._sources_current`），放弃这次结果，下次照隐去后的内容重做。锁让同一范围的请求一个接一个地做：隐去改写的是它执行时已经存下的记录和同一次请求里的内容，之后才到达的事件照原样写入，所以调用方先让聊天记录隐去，再让记忆隐去。`global` 里的记录不在处理范围内。

### 忘掉的内容不能写回

删除时，可能有模型还没返回的整理，也可能有还没整理的旧消息。为避免它们把删掉的内容写回，`store.put_notes` 写入前会调用 `_from_forgotten_locked`。下面三种笔记都不能写入：

- 笔记自己已经被忘掉。
- 它准备替换的笔记 `supersedes` 已经被忘掉。处理新说法时会使用新 ID，所以也要检查被替换的旧笔记。
- 它说的是已经忘掉的人，而且依据时间不晚于忘掉的那一刻。程序使用 `observed_at`，没有时使用 `created_at`。

前两种使用进程内的临时记录 `store._forgotten`，内容是范围和笔记 ID，以及忘掉的时间。它只保留一小时，重启后也会清空。一次整理中的模型调用不会拖过这个时间。

第三种使用范围状态里的 `forgotten_subjects`，内容是人和忘掉的时间。它随 `state.json` 长期保存。他之后说的话可以正常记录，清空整个范围时也会清掉这项记录。

`put_page` 也会去掉引用已忘掉笔记的行和简介。没有剩余内容时，整页都不写。清空范围时，还会删除 `global` 中 `origin_scope` 为这个范围的自我记录，以及根据它们写出的页面行和简介。

## 服务与调用方

`plugin.json` 声明四项服务，并写明谁能使用：

| 服务 | 调用方 |
|---|---|
| `memory.record` | `xiaoqing_chat`、`xiaoqing_agent`、`xiaoqing_life` |
| `memory.recall` | `xiaoqing_chat`、`xiaoqing_agent`、`wechat_secretary`（只接受定时任务的系统主体，范围限机主的 QQ 私聊） |
| `memory.search` | `xiaoqing_chat` |
| `memory.page` | `xiaoqing_companion`（只接受用户主体） |

本插件自己通过 `uses_services` 调用 Pendo 的 `pendo.current_items`，内容见 README 的[取用](README.md#取用)。

清空范围不使用这四项服务。`plugin.json` 声明了入口 `main.forget(scope, context)`。有人 `/xc reset` 时，Core 会和其他插件一起调用它（`core/app/plugin_context.py`）。没有清除时，由 Core 记录并重试。

插件从 `context.caller` 取得调用方名字，从 `context.principal` 取得主体和它所在的范围，不看载荷里填写的身份。这里的**主体**就是代表谁在调用的身份凭据：

| 调用方 | 主体的范围 | 可以处理哪个范围 |
|---|---|---|
| 群聊里的用户 | `g-2-qq-gq2tm` | 只能是这个范围，也可以不填 |
| 私聊里的用户 | `u-2-qq-gezdg`（绑定账号时是主账号的私聊范围） | 只能是这个范围，也可以不填 |
| 系统主体，例如聊天的定时任务 | 空 | 必须填写一个群或私聊范围，不能使用 `global` |
| life | 不用于判断 | 只能使用 `global`，也可以不填 |

插件通过 `context.capabilities.memory` 使用这些服务。各插件从下面的位置接入：

| 插件 | 位置 |
|---|---|
| `xiaoqing_chat` | `plugins/xiaoqing_chat/memory/client.py`（推送、取用、检索）、`task_scheduler.schedule_memory_persist`、`reply_plan.recall_for_reply`、`plugins/xiaoqing_chat/life/extract.py`、`post_reply_tasks._settle_memory`、`plugins/xiaoqing_chat/life/proactive.py`、`plugins/xiaoqing_chat/life/proactive_private.py`、`agent_bridge._agent_recent_self`、`commands.handle_memory` |
| `xiaoqing_companion` | `main._status_text`（`/companion status` 的记忆页）、`website.read_overview`（“小青”页的记忆页） |
| `xiaoqing_agent` | `plugins/xiaoqing_agent/memory.py`；`runtime._prepare` 开新会话时取一次，存进 `Session.memory`；`runtime._run` 收尾时写 `task` 事件，执行过带凭据的命令时先隐去 |
| `xiaoqing_life` | `plugins/xiaoqing_life/memory_bridge.py`；`main.scheduled_tick` 每次检查后发布 |

## 验证

- **插件和接口**：`tests/plugins/xiaoqing_memory/`、`tests/core/test_app_plugin_capabilities.py`，以及调用方各自的 `test_*memory*` 测试。
