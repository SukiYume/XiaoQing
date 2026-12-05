# xiaoqing_chat 架构

从一条消息开始最容易看懂这个插件。阿梨在群里发：“小青，帮我记一下”，代码会依次做这些事：

1. Core 先调用 `observe_message()`，把这句话写进聊天记录。
2. Core 再调用 `handle_smalltalk()`。插件判断是不是在叫她、现在要不要回，以及后面还有没有阿梨的新消息。
3. 在可以交给 agent 的情况下，聊天回复和 agent 判断同时开始。agent 要办事，就停掉聊天；否则继续聊天。
4. 通过参与条件后，聊天从统一记忆取材料并生成回复。本地检查返回修正原因时，最多再生成一次。
5. 发送前再检查新消息。回复拆成气泡后，每条都单独等待发送结果。
6. 只有确认发出，或者对方可能已经看到的内容，才会写进聊天。随后再启动记忆、表达学习等后台工作。

[单轮数据流](#单轮数据流)按这个顺序讲代码，后面几节再展开每一步。修改某项功能时，先看[模块地图](#模块地图)和[扩展位置](#扩展位置)。使用方法和配置见 [README](README.md)，测试步骤见[上线验收](xiaoqing_chat%E6%B5%8B%E8%AF%95.md)。

---

## 职责边界

插件运行在 XiaoQing Core 上，负责下面这些事：

1. 看消息是不是对她说的，决定要不要参与、什么时候参与。
2. 整理这段对话、当前目标和图片，再从统一记忆（`xiaoqing_memory`）取本轮要用的内容。
3. 决定现在回复、先听，还是重新想一下当前目标。
4. `chat` 负责主要回复，`reasoning` 处理推理与后台任务，`vision` 提供图像理解。
5. 把回复和图片按顺序变成 OneBot 消息。
6. 根据发送结果保存聊天和学习状态，再把消息交给统一记忆。

Core 负责读取配置、权限、模型密钥与网络请求、数据目录、消息发送与回执、插件启停，以及一次操作最多能用多久。插件只能通过 `PluginContext`、`context.capabilities` 和 Core 服务使用它们。

这里几个名字会反复出现：

| 名字 | 代码里表示什么 |
|---|---|
| `forced` | 直接起草，跳过概率抽取；`/xc`、私聊或群里明确叫她时使用。深度对话的普通私聊是例外 |
| 快照 | 这一轮开始时的一份配置，避免中途更新把它改掉 |
| 重置代际 | 保存在 `.generation` 的标记。会话重置就换成新的，旧后台任务不能把旧内容写回来 |
| 回执 | Core 对每条消息的发送结果：已发出、没发出或结果未知 |

下图按调用方和功能列出它们的关系：

```mermaid
flowchart TD
    subgraph Core["XiaoQing Core"]
        direction LR
        C1["Router & Dispatcher\n/xc · /qq · observe\nsmalltalk · name_only"]
        C2["Service & Delivery\nCapabilities: ai / media\nactions / backlog / forget"]
        C3["服务提供: chat.*\n服务调用: agent / life\nmemory / companion"]
    end
    subgraph Chat["xiaoqing_chat"]
        direction LR
        X1["入口与召唤\nmain / handlers / qq\nattention / freq / limiter"]
        X2["单轮与核心子包\nturn_* / reply_*\nllm / memory\nexpression / life"]
        X3["媒体与存储\nmedia* / runtime_state\ntask_scheduler / store_*"]
    end
    Core --> Chat
```

---

## 模块地图

### 顶层

| 模块 | 负责什么 |
|---|---|
| `plugin.json` | 声明 `/xc`、`/qq`、依赖、定时任务和需要自动重新加载的文件。申请的 capability 和使用、提供的服务见表后；`forget` 指向重置时使用的入口 |
| `main.py` | 启动和关闭插件，处理 `/xc` 并把 `/qq` 交给 `qq.py`。还提供 Core 需要的观察、定时任务、账本通知（`ledger_switched` / `urgent_offer`），以及定时消息发送前确认和结果处理（`confirm_delivery` / `settle_delivery`，由 `life/proactive.py` 导出） |
| `handlers.py` | 记录收到的消息、判断要不要聊天、限制同时生成的数量，并处理 `observe_outgoing_action`。没预料到的聊天错误由 `_reply_after_failure` 处理 |
| `agent_bridge.py` | 把私聊和群里明确叫她的话交给 agent 判断，同时继续生成聊天回复。没人叫她的群消息不会进入 agent。连续几条请求会合在一起；agent 正要问的问题如果下一条已经回答，就不发送这个问题。任务结果和发送回执也写回原来的聊天 |
| `commands.py` | `/xc` 的统计、重置、配置、记忆搜索、表达、黑话、复盘和模型切换。重置通过 `capabilities.scope_forget` 通知 Core |
| `qq.py` | `/qq` 的查看和操作。`look` 显示近期记录、消息 ID 和图片描述；`say` 用 `context.send_action` 发送，再通过 `spoken_line_receipt` 记成她的话；`groups`、`members`、`recall`、`call` 使用 `onebot_actions` |
| `chat_history.py` | 给 `/qq look` 和 agent 的 `chat.history` 服务查看聊天记录。`read_history` 按条数、关键词、发言人或是否有图筛选；会话由 Core 写进请求 |
| `handler_context.py` | 保存一轮要用的 runtime、state、chat_id、bot_name 和 AI route 句柄（内部字段名为 `secrets`，不含 API Key）；命令抛出的异常由 Core 调度器记录和回复 |
| `chat_event.py` | 从 OneBot 消息里取会话、发送者，以及是否在叫她 |
| `chat_runtime.py` | 自动加载配置，准备 AI route、`llm_call_config`、屏蔽规则和会话锁。`scheduled_lines` 用 `agent.schedules` 取私聊对象的定时任务，同时保存这个会话最近一次结果；私聊回复和办事记录都能使用。`recent_scheduled_lines` 把这份结果留给没有用户身份的 agent 后台回调 |
| `follow_ups.py` | 用 `inbound_backlog` 检查同一个人后面有没有聊天消息。命令、单独的链接、`@` 别人和空消息不算。把刚才没回答的话和“仍在跟她说”的状态交给下一条，45 秒内有效 |
| `attention_gate.py` | 记录 `@`、引用、叫名字或命令，设置直接回复标记 |
| `participation.py` | 找出只有 QQ 表情、没有内容的图片和标点的群消息，按低信息群消息处理 |
| `frequency_control.py` | 检查间隔、冷却和参与概率，记录当前会话的参与决定 |
| `generation_limiter.py` | 限制所有聊天、单个会话和单个用户同时生成多少回复，以及每个用户每天最多生成多少次。同一会话的下一轮会先等上一条回复保存结果 |
| `brain_chat.py` | 判断是否启用私聊深度对话，加入人设卡的〔深度对话〕一节，并设置思考等级和上下文长度 |
| `persona.py` | 读取名字和 `core/persona.md`，按标记取出人物事实、聊天方式、示例、办事规则和心情 |
| `smalltalk_models.py` | 保存准备好的消息（`PreparedSmalltalkTurn`）和生成结果（`GeneratedSmalltalkTurn`） |
| `turn_generation.py` | 在会话锁内写入用户消息，取得本轮参与决定；获准后准备回复所需材料 |
| `reply_plan.py` | 汇集当轮资料、人设、统一记忆与近期对话 |
| `name_call.py` | `call_bot_name_only` 从 `bot_name_only_replies` 挑一句短应答。确认发出或结果未知时写进聊天；同一个人一分钟内的下一句算在叫她，后面已有消息时不单独回复 |
| `reply_generator.py` | 请求生成并解析草稿、核对依据，必要时携带具体原因修正一次 |
| `reply_draft.py` | 保存草稿和每次尝试的结果，整理分段，并把图片接到回复里 |
| `turn_delivery.py` | 控制打字和气泡间隔，检查目标是否过期、是否要引用原话，再按每个气泡的回执保存或撤销状态。`spoken_line_receipt` 给短应答和 `/qq say` 保存发言 |
| `post_reply_tasks.py` | 回复确认发出或可能已被看到后，学习表达、更新未完话头，并记录她说过的生活内容 |
| `reply_media.py` | 连接消息、图片库和发送过程，并在确认后记录用了哪些素材 |
| `reply_payload.py` | 把文字和图片变成要显示的内容和按顺序发送的消息 |
| `message_parts.py` | 在消息片段与 `content` / `media_items` 之间转换，渲染单条消息和学习用的对话 |
| `media_registry.py` | 给历史图片保留短小、稳定的引用 |
| `context_builder.py` | 准备知识库、表达、黑话、时间和回复频率等补充信息 |
| `runtime_state.py` | 保存各个 store、会话锁、后台任务、模型选择和生成数量限制 |
| `task_scheduler.py` | 登记后台任务，把短时间内多次保存合成一次；聊天记录保存后，再交给统一记忆 |
| `store_base.py` / `runtime_state.py` | 前者提供 JSON 保存和恢复的共同方法，后者把各个 store 连接到 `context.data_dir` |
| `constants.py` | 保存多个模块共用的限制和名称 |

`plugin.json` 把插件能用什么、提供什么都写清楚：

- **申请的 capability**：`onebot_media`、`onebot_actions`、`inbound_backlog` 和 `forget_scope`。声明 `forget_scope` 后，命令通过 `capabilities.scope_forget` 使用它。
- **提供的服务**：`core.observe_outgoing_action`、`chat.history`、`chat.rhythm`、`chat.ledger_switched` 和 `chat.urgent_offer`。
- **使用的服务**：`agent.handle_turn` / `report_delivery` / `schedules`；`life.turn_context` / `export_memes`；`memory.record` / `recall` / `search`；`companion.material` / `context` / `claim` / `report_outcome` / `enabled_scopes`。

### `llm/`：模型调用与回复依据

| 模块 | 负责什么 |
|---|---|
| `gateway.py` | 通过 Core 的 AI capability 请求 route。固定了模型时只使用它，并读取返回内容 |
| `llm_config.py` | `LLMCallConfig` 保存采样、长度、超时和重试设置，用 `as_kwargs()` 交给请求；需要长文时增加长度和超时 |
| `prompt_builder.py` | 把人物资料、对话和图片摘要整理为回复提示词 |
| `postprocess.py` | 保留正文，按空行、句子、逗号和字数分成气泡，再去掉开头误带的“你：”。完整规则见 [README 的投递](README.md#投递) |
| `decorations.py` | 用 `strip_junk_tail` 删除句尾垃圾词，再根据最近 6 条已发聊天回复处理表情和波浪号。还会把句尾的表情名称换成真正的 QQ 表情。agent 当轮回复只处理装饰，不清理垃圾词；因为没有素材，会直接删掉表情名称 |
| `communication_constraints.py` | 从原话里读出停聊、句数、条数和字数要求，以及群里自己定义的词 |
| `media_evidence.py` | 标记图片是否已经读取、哪里没有看清。`INBOUND_MEDIA_MARKER_RE` 找出图片标记，`marker_visible_speech` 取出图片里的台词 |
| `reply_checker.py` | 在本地检查内容、地址、原话和不可读媒体，返回修正原因 |
| `check_result.py` | `ReplyRejected` 携带本轮无法交付回复的原因 |
| `topic_shift.py` | 新消息进来后，用 `reasoning` 判断这条回复还适不适合发送。检查失败时，直接停止发送，继续旁听 |

### `memory/`：记忆与知识

| 模块 | 负责什么 |
|---|---|
| `client.py` | 读写统一记忆。按会话的重置代际保存待发送的操作，失败后可重试。正常关闭前，先保存到磁盘 |
| `memory.py` | 保存最近的 `StoredMessage`，每个会话一份 |
| `local_ids.py` | 给会话消息分配 `mN`，并用编号查找或替换文字 |
| `memory_db.py` | 管理知识库和旧版会话使用的向量文档。重置时，去掉当前会话的文档并更新备份，保留其他会话和全局知识 |
| `vector_store.py` | 在本地计算文本哈希、查找相似内容，并让文档和缓存保持一致 |
| `person_profile.py` | 管理 `person_profiles/<会话>/.generation`。`clear_profiles_and_memory` 重置时更新这个标记，并删除向量库里的会话文档；`clear_legacy_files` 清掉当前会话在停用功能的旧文件里留下的内容。标记必须留下：删掉它会让代际变回空字符串，重置前启动的任务可能误以为自己仍有效 |
| `knowledge_base.py` | 只读取管理员允许的知识文件。所有文件都通过检查后才更新索引，有一份出错就保留原来的内容 |

### `life/`：生活连续性

| 模块 | 负责什么 |
|---|---|
| `daily_life.py` | 生成每天的小事，避免和前四天重复。每件事都有细节，还会在失败后等一会儿再试；只给当天已经到时间的内容，被问到以前时才取前几天的 |
| `schedule.py` | 读取人设卡〔作息〕，给出当前状态和今天的安排（`day_plan_text`），计算插话和打字的系数（`routine_factor`） |
| `closing_guard.py` | 私聊双方都已经道别时，决定是否不再回复 |
| `self_timeline.py` | 检查她说过的近况、打算、承诺和往事，决定保存多久、谁能看到。群里的近况、打算和往事可以共用；承诺和私聊内容只留在原来的会话。实际记录存在统一记忆，往事 `story` 保留 90 天到一年，单独读取 |
| `open_loops.py` | 定义群友未完话头和私聊里已经到时间的承诺（`OpenLoop.promise`），检查回复有没有问到，再生成提示。实际记录存在统一记忆，按说话人取出“顺便问”或“对方正在回答”；承诺只用“顺便问” |
| `extract.py` | 发送后用一次 `reasoning` 找出新的近况和未完话头。用 `memory.search` 读取旧记录，检查类别、说话人、ID 和时间，再把新操作和未推送的消息一起交给 `memory.record`。承诺有时间时写入 `due_at`。办事回复使用 `source=agent`：私聊里有排着的定时任务时，也交给模型，只有任务支持的承诺才保存。同一会话一次处理一条，提交前再检查重置代际 |
| `proactive.py` | 处理群聊主动开口；私聊和视频回话也会使用这里的起草、检查、发送前确认和结果处理。分工见下文 |
| `proactive_private.py` | 选择一个有理由联系的私聊对象，并检查次数、间隔和对方是否忙。规则见 [README 的私聊里主动找你](README.md#私聊里主动找你) |
| `proactive_state.py` | 保存上次主动说了什么、别人怎么回应、通常几点说话，以及正在发送的私聊占用了多少次数。状态见下文 |
| `push_log.py` | 把其他插件最近推送的文字和图片路径另存一份，每个会话最多 6 条，保留一天半。文字最多 3000 字；第一次要用配图时，通过 `vision` 写成文字并保存 |
| `online.py` | 用 `life.turn_context` 取网上经历、用语和表达，也取看完视频后要说的话；用 `sync_life_memes` 把梗图导入表情库。请求内容见下文 |
| `watch_requests.py` | 从文字和分享卡片里找到 B 站视频链接，把请求编号、人和会话记在 `life/watch_requests.json`。看完后，逐个确认对方仍在等（`waiting_for`），再借用主动开口的草稿、确认和结果处理。私聊占用每天次数，送达后由 `report_watched` 告诉网上生活 |

三个主动开口模块这样分工：

- `proactive.py` 用 `draft_image` 决定附图。草稿说到的素材有可用的 `media.path` 就使用它；否则按 `meme_mood` 调用 `marker_resolver.resolve_marker` 从表情库选图。图片放进 `Outgoing.image_path`，最后排在文字后面。
- `Outgoing` 保存消息内容和发送前需要检查的条件。`confirm_delivery` 查看开关、目标群、会话代际、对方刚才有没有说话、账本素材、视频请求和私聊次数，再返回 `ticket`。`settle_delivery` 使用消息键保存历史和次数，重复处理时不会算两次，并报告账本素材和到期事项。
- `run_proactive` 可以只检查指定会话，`run_woken` 使用它执行高优检查。`begin_check` / `end_check` 防止两个任务同时处理同一会话。高优检查不受她“忙”的限制，但睡觉和活跃时段仍会检查。
- `proactive_private.py` 只找账本开着的人。先检查次数和对方有没有刚说话；再用 `companion.context` 的 `busy_now` 看对方忙不忙，同一次得到的 `summary` 还会交给起草。处于试过后的冷却、间隔、上一条没回、对方正忙或不合适的时段时，只允许快到期的账本素材。如果还在试过后的冷却里，还得是上次尝试后才递来，或者才变得快到期的素材。
- 私聊分享按人物页里的兴趣选择。两人一天以上没说话时，可以再加入一件 `resonance:` / `learning:` 候选，总数仍最多 3 件。草稿的 `due_ref` 表示提到到期的事，送达后才记为已问。交出的 `Outgoing` 必须检查账本、确认起草后对方没说话，并占用私聊次数。

`proactive_state.py` 保存在磁盘上的状态：

- 上次发送和尝试的时间、当天次数、最近 20 件分享过的网上经历。已送达但账本尚未确认的素材按 ID 保留，报告成功后移除。
- 节律表：按星期和小时统计消息数量，只记账本打开的会话。定时检查用 `count_rhythm` 更新名单；账本切换时，`count_rhythm_for` 马上增加或移除。新计数先放在内存，`schedule_proactive_state_flush` 过一小段时间再保存，关闭插件时也保存。
- 私聊次数的占用：`Outgoing.key`、确认时间，以及已经处理过的消息键。`reserve` 在确认时先写到磁盘；成功发送时，一次写入就把占用改成当天次数。`release` 移除占用；Core 重启后还能按保存的回执处理结果。

状态保存失败时先留在内存，稍后再写；`reserve` 和发送结果无法确认已落盘时会报错。`forget` 同时删除节律，写入失败也会抛出错误。群记录使用 `g<群号>`，私聊使用 `private:<QQ号>`，由 `record_key` 转换。

高优名单和正在检查的会话只放在内存。`wake` 在 `WAKE_DEBOUNCE_SECONDS`（5 分钟）内只记一次，正在检查时也不记录；`take_woken` 每次取走整份名单。

`online.py` 的契约：

- 请求不包含用户 ID 和群号。没有能力、功能关闭、超时、异常或返回格式错误时，都当作空结果。
- 群里会附上统一记忆提供的话题词。普通回复只用最近两三天的几项；主动开口取这个群仍记着的内容，最多 20 项。`xiaoqing_life` 用它判断某件事是不是这个群以前聊过，并写入 `heard_here`。
- 请求还会附上 `explained_terms`：本群已经确认，并在这一轮解释过的黑话。网上生活不再解释相同的词；还没确认的不算。
- `reply_plan` 先取网上内容，再把 `life_lines`（与当前话题有关的经历）和 `heart_notes`（每轮都使用的心得）分别加进 `life_block`。`shown_keys` 标出已经有细节的内容，用来去掉自我页里只引用它们的行。`slang_notes` 加到 `jargon_explanation`；没有群内表达时，才使用 `expression_hint`。
- `sync_life_memes` 按 `life/life_memes_cursor.json` 的位置，分页读取 `life.export_memes`。再用 `emoji_library.import_external_emoji` / `remove_external_emoji` 增加或删除梗图，只修改来源以 `life:` 开头的内容。
- 对她说的话里有 B 站视频时，请求增加 `video_links` 和 `followup`。同一会话还在等的视频编号放进 `watch_ids`，每次最多 3 个。返回的 `watch.id` 只保存在聊天的 `watch_requests.json`，`watch_told` 则标记已经当场说过的内容。`agent_bridge` 先用 `mode=probe` 检查网上生活是否可用；可用时，这条消息不交给 agent。
- `scheduled_life_followups` 每 5 分钟运行。她醒着时用 `mode=followups` 取结果；每个视频每次最多给两个人起草，确认发出后用 `mode=told` 更新。没人等或找不到请求人时，也直接告诉网上生活已经结束。消息用 Core 的 `reply` 方式发回 `watch_requests.json` 里的会话，不受定时任务的目标群限制。

### `expression/`：表达与黑话

| 模块 | 负责什么 |
|---|---|
| `bw_expression_learner.py` | 从用户消息里找出表达，检查合不合适，再保存 |
| `baseline_store.py` | 表达和黑话一起使用的保存方法。读取时记住原来的内容，写回时只更新这次改过的部分，再与磁盘上的新内容合并。清理会话失败就报错，还会更新备份 |
| `bw_expression_store.py` | 保存表达。几处同时修改一条记录时，按字段合并 |
| `bw_expression_reflector.py` | 挑出还没审核的表达，发给负责审核的人 |
| `bw_reflect_tracker.py` | 保存待审核内容，处理对方的答复 |
| `bw_jargon_miner.py` | 找出黑话和它的前后文。原句解释或更正过，或者至少两段不重叠的用法能互相印证（模型明确说证据充分，引用至少两段，解释也不含糊），才把 `confirmed` 设为真；其他都先当候选 |
| `bw_jargon_store.py` | 保存每个会话的黑话。`JargonRecord.visible_to` 决定哪些会话能看见，回复、网上生活和 `/xc` 统计页都用同一规则。没有会话的旧记录保留原样，但任何会话都不能使用 |
| `bw_message_recorder.py` | 记录已经学到哪里（学习水位），避免重复处理消息 |

### `media/`：媒体

| 模块 | 负责什么 |
|---|---|
| `event_media.py` | 按原始顺序读取 OneBot 图片，检查大小，再变成可以用于聊天的文字和图片 |
| `event_media_analysis.py` | 用视觉模型看图，并补充梗图背景 |
| `sources.py` | 下载图片或用 OneBot 找回，也处理 data URL、base64 和允许读取的本地路径；检查大小并保存 |
| `loading.py` | 限制占用时间较长的图片任务，检查和读取文件，并处理动图 |
| `markers.py` | 生成 `[图片：…]` / `[表情包：…]`，判断描述是否有用，必要时使用简短描述 |
| `render_cache.py` | 按图片哈希保存摘要，限制数量和保存时间；提示词更新后重新生成 |
| `models.py` | 定义媒体类型以及分析缓存使用的版本 |
| `emoji_library.py` | 保存表情并限制谁能使用，同时更新图片的补充信息 |
| `marker_resolver.py` | 读取想发的图片描述，再找到允许使用的实际素材 |
| `qq_face.py` / `qq_face_catalog.py` | 把 QQ 表情变成名称，并合并内置目录和运行时看到的新表情 |

### 其他

| 目录 | 内容 |
|---|---|
| `config/` | `config.py` 检查设置、字段之间的限制和加载顺序；`xiaoqing_config.json` 保存默认行为；`persona.md` 是人设卡。`agent.md` 由 `xiaoqing_agent/prompts.py` 按判断、执行、批准或自述使用 |
| `media/qq_face_builtin_catalog.json` | QQ 表情的内置目录。`qq_face_catalog.py` 把它与实际收到的表情合并 |
| `utils/` | `json_parsing.py` 读取并修复模型返回的 JSON，`wall_clock.py` 按 Core 时区显示时间 |

---

## 框架入口

收到普通消息时，Core 会依次调用 `observe_message` 和 `handle_smalltalk`，后者才会真正生成回复。消息入口接收 Core 解析的 `PluginRequest` 和当次调用的上下文。

| 入口 | 谁调用 | 做什么 |
|---|---|---|
| `init(context)` | PluginManager | 允许后台任务，连接所有 store，并读取媒体记录 |
| `handle(request, context)` | Router | 处理 `/xc`；普通文字交给 `handle_smalltalk`，使用直接回复（`force_reason=command`）。`/qq` 交给 `handle_qq` |
| `observe_message(request, context)` | Dispatcher | 把收到的文字和原始片段写进聊天记录 |
| `handle_smalltalk(request, context)` | Dispatcher | 决定要不要回复，再生成和发送消息 |
| `call_bot_name_only(request, context)` | Core | 只叫名字或只 `@` 她时返回短应答，不调用模型（由 `name_call.py` 导出） |
| `observe_outgoing_action(action, context, *, source_plugin="")` | Core service | 把其他插件以她的名义发送的消息写进聊天。本插件的回复由发送回执保存，这里会跳过。敏感内容也不保存 |
| `scheduled_daily_life(context)` | 每天 05:30 的定时任务 | 准备当天的小事；关闭 `life.enable_daily_life` 时停止 |
| `scheduled_life_memes(context)` | 每小时 7、37 分 | 从 `xiaoqing_life` 同步梗图；关闭 `life.enable_life_memes` 或没有能力时停止 |
| `scheduled_memory_sync(context)` | 每小时 13、43 分 | 把还没交给统一记忆的消息和笔记操作补上 |
| `scheduled_proactive(context)` | 每 20 分钟，发往目标群 | 检查群聊和私聊主动开口。私聊只找 `xiaoqing_companion` 中开着账本的人；关闭 `proactive.enabled` 时停止 |
| `scheduled_urgent_proactive(context)` | 每分钟，发往目标群 | 用 `run_woken` 检查 `urgent_offer` 记下的会话，后面的步骤与 `scheduled_proactive` 相同。仍检查睡觉、活跃时段、次数和间隔，但不受她忙的限制；没有需要检查的会话时马上结束 |
| `scheduled_life_followups(context)` | 每 5 分钟，使用 `reply` 方式发送 | 她醒着时，把看完视频的结果发回请求视频的会话；关闭 `life.enable_watch_requests` 时停止 |
| `confirm_delivery(payload, context)` | Core（`ScheduledDelivery.confirm`） | 在三个定时消息任务真正发送前再检查一次，由插件当前加载的版本处理；允许发送时返回票据 |
| `settle_delivery(payload, delivered, message_ids, ticket, context)` | Core（`ScheduledDelivery.settle`） | 根据发送结果保存记录、更新素材，必要时使用票据放开素材 |
| `forget(scope, context)` | Core（`plugin.json` 的 `forget`） | 重置一个会话。先取消还没保存的任务，再使用会话锁调用 `commands.reset_chat_session` |
| `read_history(payload, context)` | Core service `chat.history`（`xiaoqing_agent`） | 给 agent 的 `chat_history` 查看调用者所在的会话（由 `chat_history.py` 提供） |
| `rhythm(payload, context)` | Core service `chat.rhythm`（`xiaoqing_companion`） | 返回调用者所在会话的消息数和常在时间：`{"messages", "hours"}` |
| `ledger_switched(payload, context)` | Core service `chat.ledger_switched`（`xiaoqing_companion`） | 根据 `payload["scope"]` 和 `payload["on"]` 马上开始或停止记录节律，保留原来的数据 |
| `urgent_offer(payload, context)` | Core service `chat.urgent_offer`（`xiaoqing_companion`） | 把 `payload["scope"]` 加入高优名单并马上返回；`payload["offer_id"]` 用于日志，同一会话 5 分钟内只加入一次 |
| `shutdown(context)` | PluginManager | 停止新任务，保存数据，取消后台工作并等待它们结束 |

---

## 单轮数据流

1. 入口规范化消息和附件，记录说话人、召唤信息与会话代次。普通群聊通过内容、频率和概率检查后进入生成；明确召唤直接进入回复流程。
2. `reply_plan.py` 汇集可见记忆、对话、角色资料及本轮事件。`reply_generator.py` 请求一次草稿，处理正文和媒体标记。
3. `llm/reply_checker.py` 在本地核对地址、引述及不可读媒体。空稿或依据不足时，生成器把原因加入提示，最多修正一次。被更新的轮次会检查会话状态并退出。
4. 投递层按气泡交付。确认已发送或结果未知的内容进入会话历史，明确失败的部分按回执处理。随后更新统一记忆与后台学习。
## 多模态管线

### 入站

收到图片后，先由 `media/event_media.py` 检查来源，再按原来的顺序处理 `text`、`at`、`reply`、`face`、`mface` 和 `image`：

1. `media/sources.py` 从事件 URL、data URL、base64 或允许的本地路径取文件。链接失效时，通过 `onebot_media` 使用 `get_msg` / `get_image` 找回；有多个附件时，再用文件标识对应。
2. `media/loading.py` 检查大小、像素和动图帧数，再读取或处理图片。
3. `media/event_media_analysis.py` 用 `vision` 写摘要；梗图可能另请求一次背景说明。
4. `media/render_cache.py` 按图片哈希保存摘要。提示词改变后，旧摘要会失效，下次重新生成。

图片受文件大小、像素、动图帧数、等待时间、重试次数和下载目录大小限制。表情包由 `emoji_library` 按可见范围分别保存，相似图片用感知哈希合并。`media_registry` 在聊天中保存简短的引用；旧消息不在提示词里时，后面仍能通过摘要找到图片。

### 出站

`media/marker_resolver.py` 处理 `[想发表情:…]`、`[想发QQ表情:…]` 和 `[想发图片:…]`，从允许使用的表情库、图片库、聊天图片和 QQ 表情中选择。找不到就删掉标记。`reply_payload.py` 再按顺序准备消息，最后由 `reply_media.py` 记录实际使用的素材。

---

## 状态与持久化

### 进程内状态（`runtime_state.py`）

下面这些状态只在内存里。Bot 重启后，都会重新开始：

- 每个会话的统计、锁、最近回复时间、连续次数、暂停时间和当前判断。
- 当前会话和全局使用的模型选择。
- 正在补充图片信息、学习聊天或等待保存的后台任务。
- `GenerationLimiter`，负责限制同时生成的数量。

### 持久化

大部分需要跨重启保存的状态使用 `StoreBase`，向量库有自己的保存方法。`runtime_state.py` 把它们都连接到 `context.data_dir`。JSON 先写临时文件再替换，保留 `.bak`，还会检查根对象、整数、有限浮点数、布尔值和列表内容。主文件坏了，就尝试使用备份。

如果主文件和备份都不能用，处理方式取决于数据是什么：普通 store 可能使用默认值；几个会话共用的数据会报错，防止误删其他会话。`io_persist_debounce_seconds` 决定把短时间内多次保存合在一起时要等待多久。

| 要保证什么 | 代码怎样处理 |
|---|---|
| 聊天里的 `mN` 编号 | 第一次分配时，从历史里找到最大的 `mN`。重启、长时间没聊天或缓存清空后，都从后面继续编号 |
| QQ 消息编号 | 收到发送结果时，把所有 ID 一起保存。`message_id` 是第一条，其他放进 `extra_message_ids`，之后不再补写。别人引用任意一条，都能找到原来的回复 |
| 同一会话按顺序修改 | 会话锁保存在缓存里，也通过弱引用继续管理。缓存移除后，已经在等的人仍使用同一把锁，不会同时修改 |
| 重置后不写回旧内容 | `person_profiles/<会话>/.generation` 保存重置代际。`reset_chat_session` 先清聊天记录，再用路径锁更新标记，并删除 `vdb/` 中的会话文档。接着清空各个 store、记忆推送进度（`memory_outbox.json`）、主动开口的节奏记录（含节律）、推送和视频记录，最后用 `clear_legacy_files` 清理旧文件。旧文件读不出时，其他数据已经清完。后台任务在请求模型前记下旧标记，保存前再检查；向统一记忆发送的唯一键也包含它 |
| 重置真的清掉当前会话的数据 | 共用文件用 `StoreBase._save_json` 的 `scrub_backup`，把备份写成同样内容；任何删除或写入失败都会报错，让 Core 再试。旧文件按文件名或条目的 `chat_id` 清理，范围见 [README 的运行数据](README.md#运行数据) |
| 重置怎样开始 | `/xc 重置` 先由 `commands.py` 通过 `capabilities.scope_forget` 通知 Core，再调用每个插件的 `forget`。本插件从 `main.forget` 进入上面的过程。统一记忆、账本、论文反馈、作者身份，agent 在这个会话的任务、执行记录、办事会话和工作目录，以及使用的 Codex 会话，都由对应插件清理。私聊还要清待批准项、免问清单和用户定时任务，定时任务由 Core 清理。没清成的插件会写进回复，没加载但存过数据的只显示数量；它们稍后由 Core 处理。既没加载、也没存过数据的插件直接略过，代码在 `core/app_plugin_context.py` |
| 两边同时修改表达或黑话 | 读取时记住原来的内容，保存时只合并这次的改动，保留磁盘上别人的新内容 |
| 同时更新表情库 | 添加素材和使用次数时持有索引锁。花时间的分析在锁外进行；写回前检查旧内容，只更新改过的部分 |
| 长时间空档 | 超过 `conversation_idle_gap_seconds` 时从最近一段聊天提取上下文，原始历史保留 |

### 关闭

关闭小青时，Core 停止接收新的插件调用，并在关闭时限内等待清理。插件加载与卸载见 `core/plugin_manager.py`。

`shutdown()` 先停止接收后台任务，并保存当前内容；再取消仍在运行的任务，最多等它们 2 秒。都结束后，再保存一次最后的变化。仍有任务没停下时，会抛出 `TimeoutError`，Core 记录关闭失败。Core 的所有插件共用关闭时间，所以不能一直等待后台工作。

---

## 配置生命周期

| 从哪里读取 | 放什么 |
|---|---|
| `config/config.json` → `bot_name` | 她的名字 |
| `config/config.json` → `plugins.xiaoqing_chat` | AI route、模型短名称，也可以写行为设置 |
| `plugins/xiaoqing_chat/config/xiaoqing_config.json` | 随包的聊天行为覆盖值。模型默认值、此文件和部署配置依次生效，部署配置优先 |
| `core/persona.md`（或 `personality.persona_file`） | 人设卡：事实、说话方式、例子和心情 |
| `config/secrets.json` | 模型服务的 API Key |

`chat_runtime.py` 读取 Core 配置的快照，并检查 `xiaoqing_config.json` 和人设卡有没有修改。`config/config.py` 还会检查字段范围和互相矛盾的设置，比如单个会话或用户同时生成的数量不能超过全局限制。新配置有错时，继续使用上一份；第一次加载就失败，则不能继续。只在插件内部重新读取配置时，正在回答的一轮继续使用自己的快照。


人设卡保存在 `PersonalityConfig.card`。没有标记的事实会给聊天和表达学习使用。写回复时，人物事实放在系统提示词开头，标记为〔聊天〕的内容放在末尾，靠近最近的对话。agent 使用人物事实和〔办事〕内容。

人设卡使用 `{{name}}` 表示名字，`persona.py` 会换成当前的 `bot_name`，因此不用写死。历史里的她保存成 `assistant`，显示时使用现在的名字。

---

## 错误与日志

读文件、转换数据等已知错误，会在发生的模块里处理。模型服务、Core 能力、图片处理、后台任务和插件启停是隔离边界：意外错误会记录成脱敏的类型，再按功能停止或使用已有方案。

聊天途中没有处理的错误，包括整条模型链都失败，都交给 `handlers._reply_after_failure`。它用 `log_public_error` 记录 `public_error`，不会把“操作失败：…”发进聊天。没人叫她时不说话；私聊或明确叫她时，会说一句“卡了”之类的话，同一会话 10 分钟内只说一次。

每个模块用 `logging.getLogger(__name__)` 取得 logger，再用 `LogEvent(<步骤名>, chat_id=…, …)` 记 INFO。没有单独的开关。读图失败、换到其他模型服务、agent 出错后继续聊天等情况记 WARNING。Core 会保留 QQ 号、群号、`chat_id`、profile 和原因码，只记录消息正文、回复、提示词和 URL 的长度与指纹。异常记录类型、位置和状态码等安全信息，不记录异常原文。

需要查看发给模型的提示词时，打开 DEBUG 级的 `reply.prompt`，里面仍只有角色、顺序、正文长度和指纹。各步骤用时在生成和投递阶段记录，并在 `smalltalk.done` 里写成 `timings.<阶段>`；整轮用时是 `elapsed_s`。

常用步骤：

| 步骤 | 含义 |
|---|---|
| `smalltalk.recv` | 收到消息，以及是不是在叫她 |
| `smalltalk.no_reply` | 没通过频率或概率检查；可能包含 `reason_code`、概率和抽到的数 |
| `smalltalk.ignore` / `smalltalk.closing_silence` | 命中屏蔽词 / 私聊双方已经道别 |
| `smalltalk.yield_to_follow_up` | 同一个人还在继续发，这条先不回复 |
| `smalltalk.stale.drop` | 原消息太早、话题变了、会话重置，或者对方继续发了新消息（`reason_code=sender_continued`） |
| `smalltalk.agent.decided` / `declined` / `handled` / `question_withheld` | agent 决定接手 / 不接手 / 已返回本轮结果 / 对方已经回答，所以不再提问 |
| `smalltalk.generation_limited` | 没有生成名额 |
| `reply.check.exhausted.accept` / `forced_fallback` / `proactive_silence` | 重写后发送原稿 / 使用兜底句 / 没人叫她时保持安静；人设和图片另有 `persona_grounding` / `media_grounding` 步骤 |

---

## 扩展位置

修改前，先找到真正负责这件事的模块：

| 你要改什么 | 从哪里看 |
|---|---|
| 什么时候算在叫她 | `attention_gate.py`、`handlers._resolve_attention` |
| 哪些消息没有实际内容 | `participation.py` |
| 怎样算叫她名字 | `chat_event.py` |
| 连续消息怎样等完再答 | `follow_ups.py` |
| 回复频率和插话概率 | `frequency_control.py` |
| 写回复时使用什么内容 | `context_builder.py`、`reply_plan.py`、`llm/prompt_builder.py` |
| 她的性格和说话方式 | `core/persona.md`（默认人设卡）、`persona.py`、`config/config.py` 的 `PersonalityConfig` |
| 草稿与依据检查 | `reply_generator.py`、`llm/reply_checker.py` |
| 收到图片后怎样处理 | `media/event_media.py`、`media/sources.py`、`media/event_media_analysis.py` |
| 怎样选择并发送图片 | `media/marker_resolver.py`、`reply_payload.py` |
| 聊天怎样使用长期记忆 | `memory/client.py`；保存和整理在 `plugins/xiaoqing_memory/` |
| 怎样学表达和黑话 | `expression/` |
| 数据怎样保存和恢复 | `store_base.py`；文本向量和行动记录还要看各自模块 |

新增一个独立功能时，补它自己的单元测试。要是会经过收消息、生成和发送几个阶段，再补 `handle_smalltalk()` 测试或真实模型剧本。改动保存方式时，还要检查损坏数据、同时写入和重启后的结果。具体命令与验收步骤见 [xiaoqing_chat测试.md](xiaoqing_chat%E6%B5%8B%E8%AF%95.md)。
