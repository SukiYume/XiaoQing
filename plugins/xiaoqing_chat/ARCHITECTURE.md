# 🏗️ xiaoqing_chat 架构

从一条消息开始最容易看懂这个插件。阿梨在群里发：“小青，帮我记一下”，代码会依次做这些事：

1. Core 先调用 `observe_message()`，把这句话写进聊天记录。
2. Core 再调用 `handle_smalltalk()`。插件判断是不是在叫她、现在要不要回，以及后面还有没有阿梨的新消息。
3. 在可以交给 agent 的情况下，聊天回复和 agent 判断同时开始。agent 要办事，就停掉聊天；否则继续聊天。
4. 聊天从统一记忆里取材料，必要时先规划，再写草稿、检查内容并重写不合格的部分。
5. 发送前再检查新消息。回复拆成气泡后，每条都单独等待发送结果。
6. 只有确认发出，或者对方可能已经看到的内容，才会写进聊天和规划状态。随后再启动记忆、表达学习等后台工作。

[单轮数据流](#-单轮数据流)按这个顺序讲代码，后面几节再展开每一步。修改某项功能时，先看[模块地图](#-模块地图)和[扩展位置](#%EF%B8%8F-扩展位置)。使用方法和配置见 [README](README.md)，测试步骤见[上线验收](xiaoqing_chat%E6%B5%8B%E8%AF%95.md)。

---

## 🏗️ 职责边界

插件运行在 XiaoQing Core 上，负责下面这些事：

1. 看消息是不是对她说的，决定要不要参与、什么时候参与。
2. 整理这段对话、当前目标和图片，再从统一记忆（`xiaoqing_memory`）取本轮要用的内容。
3. 决定现在回复、先听，还是重新想一下当前目标。
4. 用 `chat`、`reasoning`、`checker`、`vision` 四条 AI route（按顺序尝试的模型组）写回复、规划、审查和看图。
5. 把回复和图片按顺序变成 OneBot 消息。
6. 根据发送结果保存聊天、规划和学习状态，再把消息交给统一记忆。

Core 负责读取配置、权限、模型密钥与网络请求、数据目录、消息发送与回执、插件启停，以及一次操作最多能用多久。插件只能通过 `PluginContext`、`context.capabilities` 和 Core 服务使用它们。

这里几个名字会反复出现：

| 名字 | 代码里表示什么 |
|---|---|
| `forced` | 直接起草，不按概率抽取、不先规划；`/xc`、私聊或群里明确叫她时使用。深度对话的普通私聊是例外 |
| PFC | 规划器。根据聊天内容选择回复、先听、更新目标或查资料 |
| Heartflow | 记录多久没开口，帮助计算没人叫她时的插话概率 |
| 快照 | 这一轮开始时的一份配置或规划状态，避免中途更新把它改掉 |
| 重置代际 | 保存在 `.generation` 的标记。会话重置就换成新的，旧后台任务不能把旧内容写回来 |
| 回执 | Core 对每条消息的发送结果：已发出、没发出或结果未知 |

下图按调用方和功能列出它们的关系：

```text
XiaoQing Core
  ├─ Router ─────────────── /xc · /qq ───────────────────┐
  ├─ Dispatcher ─────────── observe_message / handle_smalltalk / call_bot_name_only
  ├─ Core service ───────── core.observe_outgoing_action │
  ├─ 服务提供 ───────────── chat.history ← xiaoqing_agent
  │                         chat.rhythm / chat.ledger_switched / chat.urgent_offer ← xiaoqing_companion
  ├─ 服务调用 ───────────── agent.handle_turn / report_delivery / schedules → xiaoqing_agent
  │                         life.turn_context / export_memes → xiaoqing_life
  │                         memory.record / recall / search → xiaoqing_memory
  │                         companion.material / context / claim / report_outcome / enabled_scopes → xiaoqing_companion
  ├─ AI capability ──────── chat / reasoning / checker / vision
  ├─ onebot_media ───────── get_msg / get_image         │
  ├─ onebot_actions ─────── /qq 调用的 OneBot 动作      │
  ├─ inbound_backlog ────── 同一发送者排着的后续消息    │
  ├─ scope_forget ───────── /xc 重置：Core 忘掉这个会话 │
  └─ Delivery ───────────── ordered batches + receipt    │
                    │                                    │
                    ▼                                    ▼
xiaoqing_chat
  ├─ 入口与编排        main / handlers / commands / qq
  ├─ 召唤与参与        attention_gate / participation / frequency_control / generation_limiter
  ├─ 单轮三阶段        turn_generation → reply_plan + reply_generator → turn_delivery
  ├─ 模型与审查        llm/
  ├─ 规划              planning/
  ├─ 记忆与知识        memory/（统一记忆的客户端、近期历史、知识库）
  ├─ 表达学习          expression/
  ├─ 生活连续性        life/
  ├─ 媒体              media/ + media_registry + reply_media + reply_payload
  └─ 运行状态与存储    runtime_state / task_scheduler / store_base / store_binding
```

---

## 📂 模块地图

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
| `handler_context.py` | 保存一轮要用的 runtime、state、chat_id、bot_name 和 AI route 句柄（内部字段名为 `secrets`，不含 API Key），并提供 `handle_errors` 装饰器 |
| `chat_event.py` | 从 OneBot 消息里取会话、发送者，以及是否在叫她 |
| `chat_runtime.py` | 自动加载配置，准备 AI route、`llm_call_config`、屏蔽规则和会话锁。`scheduled_lines` 用 `agent.schedules` 取私聊对象的定时任务，同时保存这个会话最近一次结果；私聊回复、审查和办事记录都能使用。`recent_scheduled_lines` 把这份结果留给没有用户身份的 agent 后台回调 |
| `follow_ups.py` | 用 `inbound_backlog` 检查同一个人后面有没有聊天消息。命令、单独的链接、`@` 别人和空消息不算。把刚才没回答的话和“仍在跟她说”的状态交给下一条，45 秒内有效 |
| `attention_gate.py` | 记录 `@`、引用、叫名字或命令，设置直接回复标记 |
| `participation.py` | 找出只有 QQ 表情、没有内容的图片和标点的群消息，不为它们启动规划 |
| `frequency_control.py` | 检查回复频率，计算插话概率、Heartflow 加分和作息影响，并把原因写进 `ReplyGateDecision` |
| `generation_limiter.py` | 限制所有聊天、单个会话和单个用户同时生成多少回复，以及每个用户每天最多生成多少次。同一会话的下一轮会先等上一条回复保存结果 |
| `brain_chat.py` | 判断是否启用私聊深度对话，加入人设卡的〔深度对话〕一节，并设置思考等级和上下文长度 |
| `persona.py` | 读取名字和 `config/persona.md`，按标记取出人物事实、聊天方式、示例、办事规则和心情 |
| `smalltalk_models.py` | 保存准备好的消息（`PreparedSmalltalkTurn`）和生成结果（`GeneratedSmalltalkTurn`） |
| `turn_generation.py` | 在会话锁内写入用户消息；释放锁后，选择直接回复、先规划或深度对话的直接起草 |
| `reply_plan.py` | 把一轮回复需要的材料放进 `ReplyGenerationPlan`。`recall_for_reply` 每轮只取一次统一记忆，放在事件上供规划和起草使用；`planner_memory` 取出说话人和群的页面。私聊里，`companion_lines` 用 `companion.context` 取对方当前状态，最多等 0.8 秒，只用 `summary` 前 3 行，再和定时任务放进人物事实 |
| `name_call.py` | `call_bot_name_only` 从 `bot_name_only_replies` 挑一句短应答。确认发出或结果未知时写进聊天；同一个人一分钟内的下一句算在叫她，后面已有消息时不单独回复 |
| `reply_generator.py` | 请求模型写回复，再检查链接、解析图片、审查内容或重写；请求太长时减少聊天记录。需要时还会提前阅读对话 |
| `reply_draft.py` | 保存草稿和每次尝试的结果，整理分段，并把图片接到回复里 |
| `reply_fallbacks.py` | 根据拒绝原因改写提示，删除没依据的读图气泡（`trim_unsupported_bubbles`），或在直接回复用完重写次数后，从 `ALL_FALLBACK_TEXTS` 选兜底句。读图、打招呼等还有专用回答 |
| `turn_delivery.py` | 控制打字和气泡间隔，检查目标是否过期、是否要引用原话，再按每个气泡的回执保存或撤销状态。`spoken_line_receipt` 给短应答和 `/qq say` 保存发言 |
| `post_reply_tasks.py` | 回复确认发出或可能已被看到后，学习表达、打开复盘、更新未完话头，并记录她说过的生活内容 |
| `reply_media.py` | 连接消息、图片库和发送过程，并在确认后记录用了哪些素材 |
| `reply_payload.py` | 把文字和图片变成要显示的内容和按顺序发送的消息 |
| `message_parts.py` | 在文字、图片组成的消息片段与 `content` / `media_items` 之间转换，保留原来的内容 |
| `media_registry.py` | 给历史图片保留短小、稳定的引用 |
| `context_builder.py` | 准备知识库、表达、黑话、时间和回复频率等补充信息 |
| `runtime_state.py` | 保存各个 store、会话锁、后台任务、模型选择和生成数量限制 |
| `task_scheduler.py` | 登记后台任务，把短时间内多次保存合成一次；聊天记录保存后，再交给统一记忆 |
| `store_base.py` / `store_binding.py` | 前者提供 JSON 保存和恢复的共同方法，后者把各个 store 连接到 `context.data_dir` |
| `timing.py` | 用 `accumulate_timing` 和 `append_timing` 记录一轮里各步骤用了多久 |
| `constants.py` | 保存多个模块共用的限制和名称 |

`plugin.json` 把插件能用什么、提供什么都写清楚：

- **申请的 capability**：`onebot_media`、`onebot_actions`、`inbound_backlog` 和 `forget_scope`。声明 `forget_scope` 后，命令通过 `capabilities.scope_forget` 使用它。
- **提供的服务**：`core.observe_outgoing_action`、`chat.history`、`chat.rhythm`、`chat.ledger_switched` 和 `chat.urgent_offer`。
- **使用的服务**：`agent.handle_turn` / `report_delivery` / `schedules`；`life.turn_context` / `export_memes`；`memory.record` / `recall` / `search`；`companion.material` / `context` / `claim` / `report_outcome` / `enabled_scopes`。

### `llm/`：模型调用与审查

| 模块 | 负责什么 |
|---|---|
| `gateway.py` | 通过 Core 的 AI capability 请求 route。固定了模型时只使用它，并读取返回内容 |
| `llm_config.py` | `LLMCallConfig` 保存采样、长度、超时和重试设置，用 `as_kwargs()` 交给请求；需要长文时增加长度和超时 |
| `prompt_builder.py` | 组合人物事实、对话和图片信息。`build_dialogue_prompt` 把对话写成逐行文字，最多保留 20 条（`max_items`）和指定字数（`max_chars`）：回复 1400，规划 1200，判断是否道别 2200。调用方决定先读多少：回复为 `max_context_size` 条，规划器为 `max(60, max_context_size × 3)` 条。根据最近回复，提醒她换开头、减少表情或说短一些 |
| `postprocess.py` | 保留正文，按空行、句子、逗号和字数分成气泡，再去掉开头误带的“你：”。完整规则见 [README 的投递](README.md#-投递) |
| `decorations.py` | 用 `strip_junk_tail` 删除句尾垃圾词，再根据最近 6 条已发聊天回复处理表情和波浪号。还会把句尾的表情名称换成真正的 QQ 表情。agent 当轮回复只处理装饰，不清理垃圾词；因为没有素材，会直接删掉表情名称 |
| `communication_constraints.py` | 从原话里读出停聊、句数、条数和字数要求，以及群里自己定义的词 |
| `media_evidence.py` | 标记图片是否已经读取、哪里没有看清。`INBOUND_MEDIA_MARKER_RE` 找出图片标记，`marker_visible_speech` 取出图片里的台词 |
| `local_checks.py` | 检查复读、链接、身份和只谈图片形式等问题；找出需要模型审查的风险。完整函数表见“回复审查” |
| `reply_checker.py` | 先检查本地规则，再按需调用模型，核对返回的证据。其他部分都通过后才检查篇幅；不符合要求时算 soft（语气、节奏或篇幅问题）。`TurnReadingCache` 让同一轮重复使用已经读懂的对话 |
| `evidence.py` | 对照原文，检查每条说法的来源、主体和语气 |
| `arithmetic.py` | 核对份数、折扣、单位换算和两项加减 |
| `check_result.py` | 保存 `ReplyCheckResult`，以及拒绝结果和 `ReplyRejected` |
| `topic_shift.py` | 新消息进来后，用 `reasoning` 判断这条回复还适不适合发送。检查失败时，直接停止发送，继续旁听 |

### `planning/`：行为规划

| 模块 | 负责什么 |
|---|---|
| `pfc_engine.py` | 准备上下文，执行一次规划，必要时重新想目标或查资料，最后返回要不要说话。等待动作会马上结束本轮，规划状态由发送阶段保存 |
| `pfc_action_planner.py` | 请模型从允许的动作里选择一个，并检查返回值 |
| `pfc_goal_analyzer.py` | 根据聊天和行动记录，更新短期目标 |
| `pfc_state.py` | 保存规划状态。拿到快照时登记轮次；新一轮先保存后，旧快照即使晚到也不能覆盖它，但回复本身仍会写进聊天 |
| `pfc_utils.py` | 从模型返回内容里提取列表 |
| `planned_action.py` | 保存不可修改的规划动作 |
| `goal_state.py` | 保存会话目标，判断是不是活跃话题 |
| `heartflow.py` | 记录连续几轮没开口、上次说话的时间，用来调整插话概率 |
| `action_history.py` | 保存规划选择和聊天动作，每个会话最多 200 条；`executed` 表示是否已经做完 |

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
| `review_sessions.py` | 保存人工复盘和回复策略 |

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
| `watch_requests.py` | 从文字和分享卡片里找到 B 站视频链接，把请求编号、人和会话记在 `life/watch_requests.json`。看完后，逐个确认对方仍在等（`waiting_for`），再借用主动开口的草稿、自检、确认和结果处理。私聊占用每天次数，送达后由 `report_watched` 告诉网上生活 |

三个主动开口模块这样分工：

- `proactive.py` 用 `draft_image` 决定附图。草稿说到的素材有可用的 `media.path` 就使用它；否则按 `meme_mood` 调用 `marker_resolver.resolve_marker` 从表情库选图。图片放进 `Outgoing.image_path`，最后排在文字后面。
- `Outgoing` 保存消息内容和发送前需要检查的条件。`confirm_delivery` 查看开关、目标群、会话代际、对方刚才有没有说话、账本素材、视频请求和私聊次数，再返回 `ticket`。`settle_delivery` 使用消息键保存历史和次数，重复处理时不会算两次，并报告账本素材和到期事项。每份素材反馈保存原话和标题，按三小时内最后一次明确态度分别处理。
- `run_proactive` 可以只检查指定会话，`run_woken` 使用它执行高优检查。`begin_check` / `end_check` 防止两个任务同时处理同一会话。高优检查不受她“忙”的限制，但睡觉和活跃时段仍会检查。
- `proactive_private.py` 只找账本开着的人。先检查次数和对方有没有刚说话；再用 `companion.context` 的 `busy_now` 看对方忙不忙，同一次得到的 `summary` 还会交给起草。处于试过后的冷却、间隔、上一条没回、对方正忙或不合适的时段时，只允许快到期的账本素材。如果还在试过后的冷却里，还得是上次尝试后才递来，或者才变得快到期的素材。
- 私聊分享按人物页里的兴趣选择。两人一天以上没说话时，可以再加入一件 `resonance:` / `learning:` 候选，总数仍最多 3 件。草稿的 `due_ref` 表示提到到期的事，送达后才记为已问。交出的 `Outgoing` 必须检查账本、确认起草后对方没说话，并占用私聊次数。

`proactive_state.py` 保存在磁盘上的状态：

- 上次发送和上次尝试的时间、当天次数、最近 20 件分享过的网上经历，以及最近 5 条主动发言。
- 已经说出、还在等待别人反应的账本素材（编号和标题）。成功报告后才删除，不限制数量。会话重置后，找不到记录就不会写回。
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
| `expr_utils.py` | 保存这些模块共用的小工具 |

### `media/`：媒体

| 模块 | 负责什么 |
|---|---|
| `event_media.py` | 按原始顺序读取 OneBot 图片，检查大小，再变成可以用于聊天的文字和图片 |
| `event_media_analysis.py` | 用视觉模型看图，并补充梗图背景 |
| `sources.py` | 下载图片或用 OneBot 找回，也处理 data URL、base64 和允许读取的本地路径；检查大小并保存 |
| `loading.py` | 限制占用时间较长的图片任务，检查和读取文件，并处理动图 |
| `markers.py` | 生成 `[图片：…]` / `[表情包：…]`，判断描述是否有用，必要时使用简短描述 |
| `render_cache.py` | 按图片哈希保存摘要，限制数量和保存时间；提示词更新后重新生成 |
| `models.py` / `settings.py` | 前者保存媒体类型，后者读取设置和图片目录 |
| `emoji_library.py` | 保存表情并限制谁能使用，同时更新图片的补充信息 |
| `marker_resolver.py` | 读取想发的图片描述，再找到允许使用的实际素材 |
| `qq_face.py` / `qq_face_catalog.py` | 把 QQ 表情变成名称，并合并内置目录和运行时看到的新表情 |

### 其他

| 目录 | 内容 |
|---|---|
| `config/` | `config.py` 检查设置、字段之间的限制和加载顺序；`xiaoqing_config.json` 保存默认行为；`persona.md` 是人设卡。`agent.md` 由 `xiaoqing_agent/prompts.py` 按判断、执行、批准或自述使用 |
| `media/qq_face_builtin_catalog.json` | QQ 表情的内置目录。`qq_face_catalog.py` 把它与实际收到的表情合并；`plugin.json` 的 `watch_files` 检查这个文件是否更新 |
| `utils/` | `json_parsing.py` 读取并修复模型返回的 JSON，`text.py` 提供 `clip_text`，`wall_clock.py` 按 Core 时区显示时间 |

---

## ⌨️ 框架入口

收到普通消息时，Core 会依次调用 `observe_message` 和 `handle_smalltalk`，后者才会真正生成回复。下面列出消息、命令、定时任务和其他服务使用的入口：

| 入口 | 谁调用 | 做什么 |
|---|---|---|
| `init(context)` | PluginManager | 允许后台任务，连接所有 store，并读取媒体记录 |
| `handle(command, args, event, context)` | Router | 处理 `/xc`；普通文字交给 `handle_smalltalk`，使用直接回复（`force_reason=command`）。`/qq` 交给 `handle_qq` |
| `observe_message(clean_text, event, context)` | Dispatcher | 把收到的文字和原始片段写进聊天记录 |
| `handle_smalltalk(clean_text, event, context)` | Dispatcher | 决定要不要回复，再生成和发送消息 |
| `call_bot_name_only(context)` | Core | 只叫名字或只 `@` 她时返回短应答，不调用模型（由 `name_call.py` 导出） |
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

## 💾 单轮数据流

先看完整过程，再按顺序读图下面的几步：

```text
OneBot event
  │
  ▼
observe_message
  ├─ 保留原始消息段，重建有效输入（文本 + 媒体标记）
  └─ 写入一次作用域内的用户消息
  │
  ▼
handle_smalltalk → _prepare_smalltalk_turn
  ├─ 用户配置的屏蔽词 → 结束
  ├─ 长空档 → 切换短期状态（保留原始历史）
  ├─ attention_gate.decide_attention        记录显式受众与私聊直接回复标记
  ├─ life.closing_guard                     私聊里只是收尾，且角色已收尾 → 结束
  ├─ life.schedule                          作息底色、插话与延迟乘数写到事件上
  ├─ frequency_control.decide_reply         群聊：硬频控 → 概率 → Heartflow → 沉默补偿 → 作息乘数
  ├─ 记录本轮观察到的目标
  ├─ follow_ups                             同一个人后面还排着聊天消息 → 这条记下不回，等最后一条一起回
  └─ PreparedSmalltalkTurn
  │
  ▼
agent_bridge（私聊或群里明确跟她说话，且 agent 已开启时）
  ├─ agent decide 与下面的聊天生成同时开始
  ├─ 判断为闲聊 / agent 不可用 / 出错 → 继续用生成好的回复（生成先完成时等判断出来再发）
  └─ agent 接手 → 放弃生成并让出名额 → agent act → 回复带回执返回 Core
  │
  ▼
generation_limiter.admit                    全局 / 会话 / 用户 / 日配额；会话配额排队，最新一轮优先；等上一轮回复结算
  │
  ▼
turn_generation.generate_smalltalk_turn
  ├─ 会话锁内：确保用户消息已记录，取 PFC 快照
  └─ 三条路径之一：
       forced  → 私聊和群里明确跟她说的话直接起草
       planner → 没人叫她的群消息进入 run_pfc_once → 发言决定后起草
       direct  → 私聊可选规划关闭时直接起草
         │
         ▼
       reply_plan.build（memory.recall 取一次）→ reply_generator 尝试循环
         ├─ 预读本轮（always 模式，与生成并行，各次尝试共用）
         ├─ prompt_builder → gateway(chat) → postprocess
         ├─ marker_resolver 解析媒体意图
         ├─ reply_checker：本地规则 + 语义审查
         └─ 被拒 → reply_fallbacks：定向重写 / 重规划 / 兜底 / 安静
  │
  ▼
turn_delivery.finalize_smalltalk_turn
  ├─ 过期检查（超出最近 15 条、会话重置）；新用户消息触发上下文复核，气泡之间与末条前再次检查
  ├─ 生成期间对方又发来了消息（follow_ups）→ 这条回复不发，由排在后面的那一轮回
  ├─ 要接的话不在最近 5 条里时首个气泡引用原消息
  ├─ 打字延迟（目标时长扣除已用时间），分批发送，气泡间隔（正向 WS 下中间气泡绕过 Core 的事件收集直接发出）
  ├─ 每个气泡单独结算回执：中途因过期停发，或某个气泡发送失败、结果未知时，聊天记录只记已发出的气泡
  │  （结果未知的算可能已被看到），没发出去的不记
  ├─ 投递回执确认 → 提交：助手消息（连同回执收集的全部消息 ID）、PFC、目标、Heartflow、行动历史
  │                 → 聊天记录落盘后推给 memory.record
  │                 → post_reply_tasks：表达学习、策略复盘、未完话头结算、生活记录抽取
  └─ 一个气泡都没发出 / 投递拒绝 / 异常 → 回滚待提交状态
```

图里的三个模型分别保存不同阶段的内容：`PreparedSmalltalkTurn` 是处理好的消息，`GeneratedSmalltalkTurn` 是草稿和规划结果，`ReplyPayload` 是可以发出的文字和媒体。

### 收到消息，先记下来

Core 调用 `observe_message()`。命中屏蔽词的消息不会记录；`/xc 内容` 留给后面的 `handle_smalltalk()` 记录。其他消息按原来的顺序读取文字、`@`、引用和图片。`ensure_user_message_recorded()` 在会话锁里检查最近 40 条，避免 Core 重复发送时写两遍。它还会登记图片和 `mN` 编号，安排保存；账本开着时，也更新节律。

接着，Core 调用 `handle_smalltalk()`。屏蔽词没通过就结束；距离上一条消息超过设定时间时，保留聊天记录，只清空规划、目标和行动等短期状态。`_label_other_mentions()` 会把 `@` 的其他成员写成名字，避免只剩一句不知道对谁说的“喂”。

### 判断现在要不要回

`decide_attention()` 判断消息是不是在叫她，再检查私聊收尾和作息。没人叫她的消息交给 `decide_reply()`，用上一条消息的目标判断是否活跃。判断完以后才更新本轮目标，避免当前消息把自己算成活跃话题。

通过判断的消息放进 `PreparedSmalltalkTurn`。后面如果还有同一个人的聊天消息，这一轮就停止。刚才没回的文字和“在跟她说话”的状态会交给下一轮，最多保存 45 秒。

私聊或群里明确叫她时，`answer_with_agent_or_chat()` 同时开始 agent 判断和聊天生成。判断可能比聊天先完成，也可能更晚：

- agent 要办事时，取消聊天生成，释放名额，再执行任务。
- agent 不办事时，使用聊天回复。聊天先写好，也要等 agent 判断完才能发送。
- agent 出错时，重新使用聊天流程。分享 B 站视频且网上生活可用时，直接聊天，不进入 agent。

### 取材料、规划和写回复

`GenerationLimiter.admit()` 检查名额，也确保上一条同会话回复已经处理完发送结果。每轮在 `generate_smalltalk_turn()` 中记住当前重置代际，再在锁内写入消息，并在需要时取规划快照。之后释放会话锁，按三种方式生成：

- `forced`：马上起草。
- `planner`：没人叫她的群消息，以及开启规划的深度对话私聊，进入 `run_pfc_once()`；决定说话后再起草。
- `direct`：深度对话私聊关闭规划时直接起草。

群聊选择 `wait` / `listening` 时，本轮立即结束。Core 按“群 + 用户”逐条处理消息，等待会挡住同一个人的下一条，也会一直占用生成名额。普通回复被审查拒绝时，只要会话没有重置、没有更新的轮次先保存，就写回本轮规划状态，让下一轮知道刚才发生了什么。

`prepare_reply_generation()` 把记忆、人设、图片、黑话、规划想法和本轮说明放进 `ReplyGenerationPlan`。`reply_generator.py` 使用这份材料写草稿、检查并重写，不重新取记忆。

### 发送前再看一眼聊天

`finalize_smalltalk_turn()` 检查会话重置、原消息是否还能找到，以及后面是否已有至少 15 条消息。打字等待后、气泡之间和最后一条前，都会检查新消息。如果话题变了、有人让她停下，或者后来的消息应该一起回答，就停止发送。

要回复的原话不在最近 5 条时，第一条气泡引用它。然后按文字长度等待并逐条发送。正向 WS 的中间气泡绕过 Core 的暂存区，让停顿真的看得见。最后一条放进 `DeliverySegments`，交给 Core。

### 根据发送结果保存状态

`_ReplyBubbles` 给每个气泡单独准备一份回执，并等到不再发新气泡、已发气泡都有结果后，再处理整条回复：

| 结果 | 保存什么 |
|---|---|
| 所有气泡都已发出 | 保存整条回复和全部消息 ID，再更新规划、目标、Heartflow 和行动记录 |
| 有的结果未知 | 对方可能已经看到，所以保存这条回复；未知不等于没发出 |
| 只发出一部分 | 只保存已经发出或结果未知的气泡，没有发送的部分不算她说过 |
| 一条都没有发出 | 不保存她的回复和本轮规划状态 |

收到结果后，先在会话锁中检查重置代际。规划状态还会比较轮次，避免旧结果覆盖新状态。聊天记录保存后，再交给 `memory.record`；然后启动 `spawn_post_reply_tasks()`，学习表达、更新复盘和未完话头、记录她说过的生活内容。

---

## 📌 召唤与参与

`attention_gate.decide_attention` 返回 `AttentionDecision`，由 `handlers.py` 记录并用于后面的判断：

| 字段 | 意思 |
|---|---|
| `forced` | 是否直接回复。默认包括私聊、`/xc`，以及群里 `@` 她、引用她或叫她名字。`chat_event.is_called_by_name` 检查名字；如果只 `@` 了别人，名字不算，但引用她仍算。深度对话的普通私聊不算 |
| `force_reason` | `command`、`private` 或 `addressed`。上一条是在叫她、但等这个人继续说时，下一条会改成 `continued` |
| `mentioned` / `direct_mentioned` | 前者表示是在对她说：私聊、命令、引用、叫名字或 `@` 都算；后者只表示 `@` 了她 |
| `reply_to_bot` | 引用的 `message_id` 是她的历史消息 |

没人叫她的消息由 `frequency_control.decide_reply` 依次检查：

1. `_hard_limit_reason`：最小间隔、每分钟次数、连续回复冷却，以及只有 QQ 表情或没有内容的图片。活跃话题使用更短的间隔；`@` 其他成员不会直接拦下，规划器再判断是否可以插话。两分钟内紧接她说话、又没有 `@` 别人时，不受每分钟次数和概率影响，但仍检查其他限制，并使用活跃话题的短间隔；通过后进入规划（`follows_own_reply`）。
2. `_participation_probability`：使用基础概率。活跃话题时，从基础概率和设置的活跃概率中取较大值。
3. Heartflow：把 `score - base_score` 高出的部分记为 `Δ`，调成 `probability + (1 - probability) × Δ`。负数不会降低概率。
4. `_streak_adjusted`：连续沉默 3 轮时乘 1.2，最高 0.90；5 轮及以上改乘 1.4，最高 0.95。
5. `_routine_factor_with_streak`：忙或睡时，乘 `busy_participation_factor` / `asleep_participation_factor`。连续没开口越久，限制越轻；6 轮及以上时减半。
6. 抽取一个随机数并比较。概率、随机数和沉默轮数写进 `ReplyGateDecision`，`smalltalk.no_reply` 日志也会显示。

Core 取正文时只保留文字，所以 `handlers._label_other_mentions` 把其他成员的 `@` 改成 `@名字`，放回原来的位置。文字、图片和历史都使用这份内容，规划器和回复才能看出在跟谁说。

私聊深度对话会保留第 1 步的频率检查，跳过第 2～6 步的概率计算和抽取，再按设置选择 PFC 或直接起草。群里明确叫她的消息直接起草；其他群消息通过后进入 PFC。重新想目标或查资料后，如果还没决定说话，就返回 `wait`。

---

## 🧠 规划与生成

在 `planning/pfc_engine.py` 中，PFC 每轮调用一次 `run_pfc_once`。它读取聊天片段、动作记录、目标和查到的资料，再让 `pfc_action_planner` 用 `reasoning` 选择下一步：

| 动作 | 接下来会怎样 |
|---|---|
| `direct_reply` / `send_new_message` | 使用 `_TurnGenerator.planner_reply` 起草 |
| `wait` / `listening` | 不说话，马上结束本轮。模型返回的 `wait_seconds` 只写进日志 |
| `rethink_goal` | 用 `pfc_goal_analyzer` 更新目标，再规划一次 |
| `fetch_knowledge` | 用 `memory.search` 查当前会话能看到的笔记、页面和聊天，再规划一次 |
| `end_conversation` | 再判断要不要道别，并把状态设为已结束 |
| `block_and_ignore` | 只跳过当前这条，返回 `wait` |

“最近行动”会把连续的 `wait` / `listening` 合成一条，只写数量，不带以前先听的理由。否则这些理由可能让她越来越不愿意说话。群里连续 3 条以上没开口时，还会写出沉默了多少条。

规划失败、超时、返回格式不对，或者动作不在允许范围时，群聊返回 `wait`，私聊返回 `direct_reply`。连续失败会进入等待；等待期间，群聊继续听，私聊直接起草。单次和总超时由主配置的 `reasoning` route 决定。

需要回复时，`reply_plan.py` 和 `reply_generator.py` 继续下面几步：

1. `ReplyGenerationPlan` 取近期聊天、统一记忆、表达、黑话、知识库、回应规则、规划目标和人设，以及这次模型调用的设置。同一份材料在重写时继续使用。记忆包含什么见 [README 的记忆与学习](README.md#-记忆与学习)。
2. `llm/prompt_builder.py` 写出要发给模型的消息，`llm/gateway.py` 使用 `chat` route。当前会话或全局固定模型时，通过 `pinned_model` 使用指定模型；没有固定模型且消息需要数值或单位推理时，主回复使用 `reasoning`。
3. `offers_outbound_media()` 决定要不要给可选图片和表情。用户主动要时一定给；平常只有最近 6 条聊天回复没用过表情或波浪号等装饰时，才有三成机会。其他时候，提示只写“这一条只发文字”。规划器想到的内容会作为“你刚才心里的盘算”；没有经过规划时，不加这部分。
4. `llm/postprocess.py` 分成气泡，`media/marker_resolver.py` 查找 `[想发…]` 对应的素材，`llm/reply_checker.py` 再检查内容。没通过时，`reply_fallbacks.py` 决定怎么重写或停止。
5. 模型返回 `request_too_large` 时，把聊天条数减半再试，直到 2 条。仍然太长就抛出错误。

后台任务使用 `llm_call_config(cfg, foreground=False)` 读取主配置里的 `reasoning` 设置，再请求同一个 route。密钥、网络请求、超时、重试和换备用模型，都由 Core 的 AI capability 处理。

---

## ✅ 回复审查

### 本地规则（`llm/local_checks.py`）

本地规则可以直接检查明显问题。`heuristic_check` 先检查空回复、重复和连续发言，其余由各自的函数负责。图片或 QQ 表情本身重复时，不做文字重复检查：

| 检查什么 | 函数与规则 |
|---|---|
| 空回复 | `heuristic_check` |
| 完全一样或太像 | 与最近 `max_repeat_compare` 条聊天回复相同，或相似度不低于 `similarity_threshold` |
| 整句重复 | 最近 `max_repeat_compare` 条里已有同一句，去掉标点后至少 8 个字 |
| 只改了几个字 | `_near_copy_of_recent` 去掉 `[…]` 标记和标点，与最近 6 条比较：8～11 个字为 0.80，12 个字以上为 0.75；更短不检查 |
| 一直是她在说 | 连续 `max_assistant_in_row` 条都是她的聊天回复；中间出现用户消息就重新算 |
| 自称 AI | `persona_break_check`：自称 AI、模型、机器人，或谈起提示词；否认、反问和假设不算 |
| 没有出处的链接 | `ungrounded_link_check`：别人发的消息、图片结果和资料里都找不到网址、域名或邮箱。回复写好后、送审前检查；带反引号代码的回复不检查 |
| 没有依据的自身经历 | `grounded_self_history_check`：关闭 `allow_low_stakes_persona_fiction` 后，拦下没有资料支持的第一人称经历、关系、习惯和状态。打开时，本地只识别风险 |
| 群友的经历 | `grounded_context_history_check`：找到没有原话支持的经历、习惯、状态或打算。`risk` 模式用它决定是否送审，不会单独拦下回复 |
| 性别称呼 | `persona_identity_consistency_check`：自称或别人对她的称呼不能与人设冲突 |
| 只谈图片形式 | `media_meta_reply_check`：对方只发媒体时，没有接住内容，只在谈“图片”或“表情”，或者把图片标签当成需要解释的词 |
| 解释为什么接话 | `narrated_motive_check`：没人问原因，却以“因为”开头。回复写好后、送审前检查，作为 soft 重写 |

对方要求几句话时，`requested_sentence_count` 与实际句数必须一致。`requires_configured_profile_boundary` 找出不透露的资料：关闭语义审查后，由本地规则检查；重写和兜底也会用到它。

`requires_llm_semantic_check` 会找出 `risk` 模式需要审查的风险；`_needs_remote_review` 还会检查群友经历、不要追问和看图内容。

### 语义审查（`llm/reply_checker.py`）

语义审查把规则和 JSON 材料分成两条消息。三段提示词分别是 `_EVIDENCE_REVIEW_PROMPT`（检查依据）、`_TURN_READING_PROMPT`（只读对话）和 `_SEMANTIC_REVIEW_PROMPT`（核对意思）。它们只写几条通用原则，具体边界放在人设卡和本地检查中。证据审查会先写出说法和依据，再判断下面几项：

| 检查什么 | 返回字段 |
|---|---|
| 有没有接住当前对话 | `context_coherent`、`context_claims`。后者用 `source_ids` 指出对话证据编号 |
| 说话人是否正确 | `speaker_correct` |
| 有没有按要求做 | `instruction_followed` |
| 事实对不对 | `factually_plausible` |
| 符不符合人设 | `persona_grounded`、`persona_claims`。坚持真人身份或开玩笑带过可以通过；承认是 AI、模型或程序，或者提到提示词、系统设定和指令，会判为 false。`agrees_offline` 还会检查是否答应见面、一起出门、收寄东西、语音或视频；人设写明“只在线上来往”且它为 true，就算人设硬错误 |
| 图片说法有没有依据 | `image_evidence_respected`、`visual_claims` |
| 有没有模板话 | `non_template` |

本地会继续检查模型写的证据：

- `llm/evidence.py` 对照原文，确认来源、主体和语气。统一记忆里的每一行人物或群页也有编号（`m1`、`m2`……），说到群友时，可以引用她从统一记忆里取到的内容。
- `llm/arithmetic.py` 检查数字和计算。
- 有些模型会把 `response_format` 当成答案的外壳，将审查结果放进 `{"type": "json_object", "content": …}`。`_checker_payload` 会从 `content` 里的对象或 JSON 字符串读取结果。

打开 `enable_semantic_checker` 后，另一路只看原来的聊天、当前发言、说话人、群内用语和角色名，不看回复。读懂以后，再检查回复有没有弄错人物、时间、是否完成或双方的态度。两路同时运行，共用 `ai.routes.checker.total_timeout_seconds`。

硬错误通常都会生效。唯一的分歧例外是：证据审查已经通过，语义审查只认为某句没有依据，而且这句没有数字，这时改成 soft。

`TurnReadingCache` 会保存这一轮读懂的内容，避免重写时重复请求：

- `always` 模式在写回复时就开始读；`risk` 模式需要审查时才开始。
- 真正审查时等待这份内容，再检查回复。
- 重写时，如果原材料没有变化，就继续使用。聊天变短或材料变化时，重新读取。
- 审查超时只停止当前等待，正在进行的阅读可以留给下一次。
- 阅读失败或格式不对，就把这次审查标记为不可用，并清空缓存；下一次再读。
- 写完回复后，取消还没用完的阅读任务。

`llm/media_evidence.py` 让生成和审查使用相同的图片说明，并区分“有图片”和“已经读出内容”。图片没读出来时，只能像群友一样说没加载出来，不用“画面”“读取”“解析”这类客服说法。附和对方对未知画面的评价，也等于说自己看过，同样需要依据。

### 不可用策略

审查模型不可用时，结果会写成 `severity="infra"`、`failure_code="checker_unavailable"`：

- `always`：不发没有审查过的回复。直接回复使用 `NOT_READY_FALLBACK`，没人叫她时保持安静。
- `risk`：只要通过本地规则，通常仍会发出。关闭 `allow_low_stakes_persona_fiction` 后，如果问题涉及她自己的资料，会用 `persona_grounding` 拒绝这一稿，再决定重写或换成兜底句。

### 重写与兜底（`reply_fallbacks.py`）

本地复查通过，是指没有空回复、重复、连续发言或 `media_meta_reply_check` 问题。没有出处的链接属于硬错误，即使重写次数用完也不能发送原稿。

| 出现什么情况 | 接下来怎么做 |
|---|---|
| 普通 soft，且本地复查通过 | 直接发送，记 `reply.check.soft_pass`。`instruction_following`、`media_grounding` 和 `checker_unavailable` 例外 |
| 只有几句读图说法没有依据，其余已经通过 | 删除对应气泡，发出剩余内容，记 `reply.check.trimmed`。没有剩余内容、无法定位气泡、包含图片素材，或用户要求了篇幅，就按下一行处理 |
| 还能重写 | 根据 `failure_code` 告诉模型哪里需要改。soft 只改语气和措辞，hard 要严格使用看得到的证据 |
| 没人叫她，重写次数已用完 | `persona_grounding`、`context_grounding` 和 `instruction_following` 保持安静。需要重新规划的其他问题抛出 `ReplyRejected`，由 `handle_smalltalk()` 在 `max_replan` 次以内重新运行这一轮；不需要规划时也保持安静 |
| 直接回复，次数已用完，且本地复查通过 | 只剩 soft，或 hard 不属于人设、图片或审查失败时，仍可以发送，记 `reply.check.exhausted.accept` |
| 直接回复，次数已用完，但不能使用原稿 | 根据问题选择兜底句，避开刚说过的内容；最后使用 `PRESENCE_FALLBACK`。普通情况记 `reply.check.exhausted.forced_fallback`，图片和人设分别记 `reply.check.exhausted.media_grounding` / `persona_grounding` |

固定的兜底句集中在 `ALL_FALLBACK_TEXTS`，测试用它检查回复是否用完了重写次数。根据名字或公开身份生成的句子，则通过步骤日志识别。

---

## 🖼️ 多模态管线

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

## 💾 状态与持久化

### 进程内状态（`runtime_state.py`）

下面这些状态只在内存里。Bot 重启或插件重载后，都会重新开始：

- 每个会话的统计、锁、最近回复时间、连续次数、暂停时间和当前判断。
- 当前会话和全局使用的模型选择。
- 正在补充图片信息、学习聊天或等待保存的后台任务。
- `GenerationLimiter`，负责限制同时生成的数量。

### 持久化

大部分需要跨重启保存的状态使用 `StoreBase`，行动记录和向量库有自己的保存方法。`store_binding.py` 把它们都连接到 `context.data_dir`。JSON 先写临时文件再替换，保留 `.bak`，还会检查根对象、整数、有限浮点数、布尔值和列表内容。主文件坏了，就尝试使用备份。

如果主文件和备份都不能用，处理方式取决于数据是什么：普通 store 可能使用默认值；几个会话共用的数据会报错，防止误删其他会话；复盘会话会把坏文件改名留存。`io_persist_debounce_seconds` 决定把短时间内多次保存合在一起时要等待多久。

| 要保证什么 | 代码怎样处理 |
|---|---|
| 聊天里的 `mN` 编号 | 第一次分配时，从历史里找到最大的 `mN`。重启、长时间没聊天或缓存清空后，都从后面继续编号 |
| QQ 消息编号 | 收到发送结果时，把所有 ID 一起保存。`message_id` 是第一条，其他放进 `extra_message_ids`，之后不再补写。别人引用任意一条，都能找到原来的回复 |
| 同一会话按顺序修改 | 会话锁保存在缓存里，也通过弱引用继续管理。缓存移除后，已经在等的人仍使用同一把锁，不会同时修改 |
| 重置后不写回旧内容 | `person_profiles/<会话>/.generation` 保存重置代际。`reset_chat_session` 先清聊天记录，再用路径锁更新标记，并删除 `vdb/` 中的会话文档。接着清空各个 store、记忆推送进度（`memory_outbox.json`）、主动开口的节奏记录（含节律）、推送和视频记录，最后用 `clear_legacy_files` 清理旧文件。旧文件读不出时，其他数据已经清完。后台任务在请求模型前记下旧标记，保存前再检查；向统一记忆发送的唯一键也包含它 |
| 重置真的清掉当前会话的数据 | 共用文件用 `StoreBase._save_json` 的 `scrub_backup`，把备份写成同样内容；任何删除或写入失败都会报错，让 Core 再试。旧文件按文件名或条目的 `chat_id` 清理，范围见 [README 的运行数据](README.md#-运行数据) |
| 重置怎样开始 | `/xc 重置` 先由 `commands.py` 通过 `capabilities.scope_forget` 通知 Core，再调用每个插件的 `forget`。本插件从 `main.forget` 进入上面的过程。统一记忆、账本、论文反馈、作者身份，agent 在这个会话的任务、执行记录、办事会话和工作目录，以及使用的 Codex 会话，都由对应插件清理。私聊还要清待批准项、免问清单和用户定时任务，定时任务由 Core 清理。没清成的插件会写进回复，没加载但存过数据的只显示数量；它们稍后由 Core 处理。既没加载、也没存过数据的插件直接略过，代码在 `core/app_forget.py` |
| 两边同时修改表达或黑话 | 读取时记住原来的内容，保存时只合并这次的改动，保留磁盘上别人的新内容 |
| 同时更新表情库 | 添加素材和使用次数时持有索引锁。花时间的分析在锁外进行；写回前检查旧内容，只更新改过的部分 |
| 很久没聊后重新开始 | 超过 `conversation_idle_gap_seconds` 时保留全部聊天记录，只清空目标、PFC 和行动记录等短期状态 |

### 关闭

重载时，Core 先读取并检查新版本的 Manifest 和源码指纹，再停止接收旧版本的新调用，并取消正在执行的调用，不会等它们正常完成。调用在限时内全部退出后，才执行旧版本的 `shutdown()`，然后加载并启动新版本。因此，这时没完成的回复可能中断。代码顺序见 `core/plugin_generation.py`。

`shutdown()` 先停止接收后台任务，并保存当前内容；再取消仍在运行的任务，最多等它们 2 秒。都结束后，再保存一次最后的变化。仍有任务没停下时，会抛出 `TimeoutError`，Core 记录关闭失败。Core 的所有插件共用关闭时间，所以不能一直等待后台工作。

---

## ⚙️ 配置生命周期

| 从哪里读取 | 放什么 |
|---|---|
| `config/config.json` → `bot_name` | 她的名字 |
| `config/config.json` → `plugins.xiaoqing_chat` | AI route、模型短名称，也可以写行为设置 |
| `plugins/xiaoqing_chat/config/xiaoqing_config.json` | 频率、规划、记忆、图片和人设开关。它与上一行逐层合并，部署配置优先 |
| `plugins/xiaoqing_chat/config/persona.md`（或 `personality.persona_file`） | 人设卡：事实、说话方式、例子和心情 |
| `config/secrets.json` | 模型服务的 API Key |

`chat_runtime.py` 读取 Core 配置的快照，并检查 `xiaoqing_config.json` 和人设卡有没有修改。`config/config.py` 还会检查字段范围和互相矛盾的设置，比如单个会话或用户同时生成的数量不能超过全局限制。新配置有错时，继续使用上一份；第一次加载就失败，则不能继续。只在插件内部重新读取配置时，正在回答的一轮继续使用自己的快照。

`xiaoqing_config.json` 也写在 `plugin.json` 的 `watch_files` 里。打开 `enable_plugin_watcher` 后，修改它会重载整个插件，正在执行的调用会被取消。人设卡不在 `watch_files` 里，只由 `chat_runtime.py` 重新读取。

人设卡保存在 `PersonalityConfig.card`。没有标记的事实会给规划、表达学习和审查使用。写回复时，人物事实放在系统提示词开头，标记为〔聊天〕的内容放在末尾，靠近最近的对话。agent 使用人物事实和〔办事〕内容。

人设卡使用 `{{name}}` 表示名字，`persona.py` 会换成当前的 `bot_name`，因此不用写死。历史里的她保存成 `assistant`，显示时使用现在的名字。

---

## 🔐 错误与日志

读文件、转换数据等已知错误，会在发生的模块里处理。模型服务、Core 能力、图片处理、后台任务和插件启停是隔离边界：意外错误会记录成脱敏的类型，再按功能停止或使用已有方案。

聊天途中没有处理的错误，包括整条模型链都失败，都交给 `handlers._reply_after_failure`。它用 `log_public_error` 记录 `public_error`，不会把“操作失败：…”发进聊天。没人叫她时不说话；私聊或明确叫她时，会说一句“卡了”之类的话，同一会话 10 分钟内只说一次。

每个模块用 `logging.getLogger(__name__)` 取得 logger，再用 `LogEvent(<步骤名>, chat_id=…, …)` 记 INFO。没有单独的开关。读图失败、换到其他模型服务、agent 出错后继续聊天等情况记 WARNING。Core 会保留 QQ 号、群号、`chat_id`、profile 和原因码，只记录消息正文、回复、提示词和 URL 的长度与指纹。异常记录类型、位置和状态码等安全信息，不记录异常原文。

需要查看发给模型的提示词时，打开 DEBUG 级的 `reply.prompt`，里面仍只有角色、顺序、正文长度和指纹。各步骤用时由 `timing.py` 记录，并在 `smalltalk.done` 里写成 `timings.<阶段>`；整轮用时是 `elapsed_s`。

常用步骤：

| 步骤 | 含义 |
|---|---|
| `smalltalk.recv` | 收到消息，以及是不是在叫她 |
| `smalltalk.no_reply` | 没通过频率或概率检查，或者规划器决定先听；可能包含 `reason_code`、概率和抽到的数 |
| `smalltalk.ignore` / `smalltalk.closing_silence` | 命中屏蔽词 / 私聊双方已经道别 |
| `smalltalk.yield_to_follow_up` | 同一个人还在继续发，这条先不回复 |
| `smalltalk.stale.drop` | 原消息太早、话题变了、会话重置，或者对方继续发了新消息（`reason_code=sender_continued`） |
| `smalltalk.agent.decided` / `declined` / `handled` / `question_withheld` | agent 决定接手 / 不接手 / 已返回本轮结果 / 对方已经回答，所以不再提问 |
| `smalltalk.generation_limited` | 没有生成名额 |
| `smalltalk.forced_direct` / `smalltalk.pfc.done` / `smalltalk.planner.disabled` | 直接起草 / PFC 规划结束 / 私聊没有启用规划 |
| `reply.checker.skip` | 重复、链接或解释动机等问题先被本地拦下，没有送审 |
| `reply.check.start` / `result` / `regen` / `timeout` / `error` | 开始审查 / 审查结果 / 再写一稿 / 超时 / 请求失败 |
| `reply.check.soft_pass` / `reply.check.trimmed` | 轻微语气问题直接发送 / 删掉没有依据的看图说法后发送 |
| `reply.check.exhausted.accept` / `forced_fallback` / `proactive_silence` | 重写后发送原稿 / 使用兜底句 / 没人叫她时保持安静；人设和图片另有 `persona_grounding` / `media_grounding` 步骤 |

---

## 🛠️ 扩展位置

修改前，先找到真正负责这件事的模块：

| 你要改什么 | 从哪里看 |
|---|---|
| 什么时候算在叫她 | `attention_gate.py`、`handlers._resolve_attention` |
| 哪些消息没有实际内容 | `participation.py` |
| 怎样算叫她名字 | `chat_event.py` |
| 连续消息怎样等完再答 | `follow_ups.py` |
| 回复频率和插话概率 | `frequency_control.py` |
| 回复、等待或更新目标 | `planning/` |
| 写回复时使用什么内容 | `context_builder.py`、`reply_plan.py`、`llm/prompt_builder.py` |
| 她的性格和说话方式 | `config/persona.md`（运行时提示词）、`persona.py`、`config/config.py` 的 `PersonalityConfig` |
| 内容怎么审查 | `llm/local_checks.py`（本地）、`llm/reply_checker.py`（模型审查） |
| 拒绝后怎样重写或换一句 | `reply_fallbacks.py` |
| 收到图片后怎样处理 | `media/event_media.py`、`media/sources.py`、`media/event_media_analysis.py` |
| 怎样选择并发送图片 | `media/marker_resolver.py`、`reply_payload.py` |
| 聊天怎样使用长期记忆 | `memory/client.py`；保存和整理在 `plugins/xiaoqing_memory/` |
| 怎样学表达和黑话 | `expression/` |
| 数据怎样保存和恢复 | `store_base.py`；文本向量和行动记录还要看各自模块 |

新增一个独立功能时，补它自己的单元测试。要是会经过收消息、生成和发送几个阶段，再补 `handle_smalltalk()` 测试或真实模型剧本。改动保存方式时，还要检查损坏数据、同时写入和重启后的结果。具体命令与验收步骤见 [xiaoqing_chat测试.md](xiaoqing_chat%E6%B5%8B%E8%AF%95.md)。
