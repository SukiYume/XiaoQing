# xiaoqing_chat 架构

`xiaoqing_chat` 是 XiaoQing 的拟人聊天插件，在插件层作为 `ambient_chat` 角色接收没人叫她的群消息，也接收私聊和 `/xc` 的聊天。这篇文档写给要读或修改代码的人：模块怎么分工、一条消息从收到到发出再到保存怎么走、数据怎么存、改某件事该去哪里，最后是测试与验收。使用方法、命令清单、全部配置和排障见 [README](README.md)。

文中路径除非写全，都相对 `plugins/xiaoqing_chat/`。

---

## 职责边界

插件运行在 XiaoQing Core 上，负责下面这些事：

1. 看消息是不是对她说的，决定要不要参与、什么时候参与。
2. 整理这段对话、当前图片和人设，再从统一记忆（`xiaoqing_memory`）取本轮要用的内容。
3. 请 `chat` 起草回复，`reasoning` 处理数值类回复和后台任务，`vision` 提供图像理解，`embedding` 给群友的说法算语义向量。
4. 本地核对草稿的依据，必要时带着原因修正一次。
5. 把回复和图片按顺序变成通道消息，每个气泡单独等待发送结果。
6. 根据发送结果保存聊天和学习状态，再把消息交给统一记忆。

Core 负责读取配置、权限、模型密钥与网络请求、数据目录、消息发送与回执、插件启停，以及一次操作最多能用多久。插件只能通过 `PluginContext`、`context.capabilities` 和 Core 服务使用它们。插件申请的 capability、提供和使用的服务见 [README 的依赖、能力与服务](README.md#3-依赖能力与服务)。

这里几个名字会反复出现：

| 名字 | 代码里表示什么 |
|---|---|
| `forced` | 直接起草，跳过概率抽取；`/xc`、私聊、群里明确叫她和 `continued` 使用，`force_reason` 是 `command`、`private`、`addressed` 或 `continued` |
| 快照 | 这一轮开始时的一份配置，避免中途更新把它改掉 |
| 重置代际 | 保存在 `person_profiles/<会话>/.generation` 的标记。会话重置就换成新的，旧后台任务不能把旧内容写回来 |
| 回执 | Core 对每条消息的发送结果：已发出、没发出或结果未知 |

下图按调用方和功能列出它们的关系：

```mermaid
flowchart TD
    subgraph Core["XiaoQing Core"]
        direction LR
        C1["Router & Dispatcher\n/xc · /channel · observe\nsmalltalk · name_only"]
        C2["Service & Delivery\nCapabilities: ai / media\nactions / backlog / forget"]
        C3["服务提供: chat.*\n服务调用: agent / life\nmemory / companion"]
    end
    subgraph Chat["xiaoqing_chat"]
        direction LR
        X1["入口与召唤\nmain / handlers / chat_event\nfollow_ups / frequency_control\ngeneration_limiter"]
        X2["单轮与核心子包\nturn_* / reply_*\nllm / memory\nexpression / life"]
        X3["媒体与存储\nmedia* / runtime_state\ntask_scheduler / store_base"]
    end
    Core --> Chat
```

---

## 身份和会话范围

私聊历史、递增消息编号、待写记忆、表达学习、主动节律和互动反馈按主账号的会话范围归档，群历史按群所在通道和群标识归档。`event_chat_id` 经 `scoped_owner` 把私聊账号换成主账号，所以副账号和主账号的私聊是同一份历史。`StoredMessage` 的 `channel_id`、`target_id` 和消息编号一起标明原始会话。新消息有独立的 `event_id`，补推与重试沿用同一个事件键。

绑定副账号时，`plugin.json` 的 `owner_data` 指向 `main.migrate_owner`，由 `memory/ownership.py` 在 Core 的身份迁移事务里检查副账号的数据，并按 `/link <code> --merge` 的确认决定是否合并：历史按时间合并并重排本地编号，表达、黑话、主动联系记录和推送记录改记到主账号。短期窗口保留最近 200 条，超出窗口且尚未同步的消息进入记忆队列。`/xc reset` 按主账号的范围清理。解绑保留已归档的主账号数据。

直接回复、视频回话和分段发送沿用请求地址，主动私聊统一发往主账号。适配器通过 `channel_media.builtin_stickers` 声明内置表情支持，并把通用表情段转换成平台消息。

---

## 模块地图

### 顶层

| 模块 | 负责什么 |
|---|---|
| `plugin.json` | 声明 `/xc`、`/channel`、六个定时任务、依赖、capability 和服务，以及 `forget`（`main.forget`）和 `owner_data`（`main.migrate_owner`）两个入口。`message_roles` 是 `ambient_chat`，让没人叫她的群消息也交给她 |
| `__init__.py` | 包说明，没有逻辑 |
| `main.py` | 启动和关闭插件，处理 `/xc` 并把 `/channel` 交给 `channel_admin.py`。还提供 Core 需要的观察、定时任务、账本通知（`ledger_switched` / `urgent_offer`）、`rhythm` 和 `day` 服务，以及定时消息发送前确认和结果处理（`confirm_delivery` / `settle_delivery`，由 `life/proactive.py` 导出） |
| `handlers.py` | 记录收到的消息、判断要不要聊天、限制同时生成的数量，并处理 `observe_outgoing_action`。`_group_audience` 判断没叫她的群消息是不是在叫别人、是不是在接她的话（规则见 [README 的普通群聊的参与条件](README.md#普通群聊的参与条件)）。没预料到的聊天错误由 `_reply_after_failure` 处理。`call_bot_name_only` 从 `bot_name_only_replies` 挑一句短应答。确认发出或结果未知时写进聊天；同一个人一分钟内的下一句算在叫她，后面已有消息时不单独回复 |
| `agent_bridge.py` | 把私聊和群里明确叫她的话交给 agent 判断，同时继续生成聊天回复。没人叫她的群消息不会进入 agent。连续几条请求会合在一起；agent 正要问的问题如果下一条已经回答，就不发送这个问题。agent 接手时先把这句话登记进聊天记录，再让它动手；当轮回复经 `finish_agent_text` 收尾，任务结果和发送回执也写回同一个会话的聊天记录。给 agent 的 `chat.finish_text` 和 `chat.redact` 两项服务也在这里 |
| `commands.py` | `/xc` 的统计、重置、配置、记忆搜索、表达、黑话和模型切换。重置通过 `capabilities.scope_forget` 通知 Core |
| `channel_admin.py` | `/channel` 的查看和操作。`look` 显示近期记录、消息 ID 和图片描述；`say` 用 `context.send_action` 发送，再通过 `spoken_line_receipt` 记成她的话；`groups`、`members`、`recall`、`call` 使用 `channel_actions` |
| `chat_history.py` | 给 `/channel look` 和 agent 的 `chat.history` 服务查看聊天记录。`read_history` 按条数、关键词、发言人或是否有图筛选；只读调用方主体所在的会话 |
| `chat_event.py` | 从标准消息里取会话、发送者，以及是否在叫她。判断 `@`、引用、叫名字，决定直接回复标记（`decide_attention`），并把 `@` 别人的对象换成展示名 |
| `chat_runtime.py` | 行为配置文件或人设卡的修改时间变了，或者 Core 配置快照换了一代（只在写入密钥时）时重新加载配置，准备 AI route、屏蔽规则和会话锁。`scheduled_lines` 用 `agent.schedules` 取说话人在这个会话排着的定时任务（私聊里是他的全部，群里是他在这个群排的），同时保存这个会话最近一次结果；私聊的聊天回复把它写进提示词，办事回复（私聊和群里）发出后用它核对她答应以后再办的事，群里的闲聊回复不取。`recent_scheduled_lines` 把这份结果留给没有用户身份的 agent 后台回调。`HandlerContext` 保存一轮要用的 runtime、state、chat_id、bot_name 和 AI route 句柄（内部字段名为 `secrets`，不含 API Key）；有入站事件时用 `from_event`，服务调用用 `for_chat` |
| `follow_ups.py` | 用 `inbound_backlog` 检查同一个人后面有没有聊天消息。命令、单独的链接、`@` 别人和空消息不算。`yields_to_follow_up` 决定这一轮让不让，`carry_turn` 把没回答的话和“仍在跟她说”的状态交给下一条，45 秒内有效；生成前和投递前都用它们 |
| `frequency_control.py` | 检查间隔、冷却、每分钟上限和参与概率，返回这一轮的参与决定（`ReplyGateDecision`）。接她话的消息（`follows_own_reply`）用较短的间隔、不算每分钟上限、不抽签。找出只有内置表情、没有内容的图片和标点的群消息，按低信息群消息处理 |
| `generation_limiter.py` | 限制所有聊天、单个会话和单个用户同时生成多少回复，以及每个用户每天最多生成多少次。同一会话的下一轮会先等上一条回复保存结果 |
| `persona.py` | 按配置找到人设卡，路径优先级见 [人设卡的写法](README.md#人设卡的写法)。`core/sdk/persona.py` 按标记取出人物事实、聊天方式、闲聊示例、办事口吻、心情和作息 |
| `turn_generation.py` | 在会话锁内写入用户消息，获准后在锁外请求草稿；没有可发的回复而又是直接回复时，从 `fallback_idle_replies` 挑一句 |
| `reply_plan.py` | 汇集当轮资料：统一记忆、近期对话、人设、网上生活、反应规则和可发素材，生成 `ReplyGenerationPlan` 供每次尝试复用 |
| `reply_generator.py` | 请求生成并解析草稿、核对依据，必要时携带具体原因修正一次。既不是 `forced`、也不是接她话（`follows_up`）的一轮，模型输出里有 `SKIP_TURN_RE` 认出的不接标记时记 `reply.skip`，不发也不重新生成。`finish_reply_text` 是她说出口的话发出前的收尾，聊天回复和办事的话共用：去句尾垃圾词、收拾装饰、处理出站标记、清掉误带的前缀和引号，聊天回复再分成气泡。之后把图片接到回复里；每次模型返回后核对这一轮是否已经作废 |
| `turn_delivery.py` | 控制打字和气泡间隔，检查目标是否过期、是否要引用原话，再按每个气泡的回执保存或撤销状态。`spoken_line_receipt` 给短应答和 `/channel say` 保存发言 |
| `post_reply_tasks.py` | 回复确认发出或可能已被看到后，结算记忆取用和未完话头，并记录她说过的生活内容 |
| `reply_media.py` | 连接消息、图片库和发送过程，并在确认送达后给表情包记一次使用 |
| `reply_payload.py` | 把文字和图片变成要显示的内容和按顺序发送的消息。保存一轮回复共用的现场（`SmalltalkTurn`）：处理上下文、事件、文字、是否被叫到，以及生成和投递过程中补上的本地 ID、会话代际和耗时 |
| `message_parts.py` | 在消息片段与 `content` / `media_items` 之间转换，渲染单条消息和学习用的对话 |
| `media_registry.py` | 给历史图片保留短小、稳定的引用 |
| `context_builder.py` | 准备群友的说法、黑话和工具状态（时间、场景、回复频率）等补充信息。`expression_context` 挑每轮给她参考的 3 句说法：按和对方这句话的语义相似度排，一处字面重合折算成 0.02 的相似度，只在语义相近的几句之间分先后；这句话的向量最多等 1.5 秒，拿不到时只看字面。`lexical_tokens` / `lexical_overlap` 是给说法、黑话和表情候选排先后共用的字面重合打分 |
| `runtime_state.py` | 保存各个 store、会话锁、等防抖的保存任务、后台任务、模型选择和生成数量限制。给会话消息分配 `mN`，并判断要接的那句话离现在多远（最近 5 条直接回复，超过 15 条就丢弃） |
| `task_scheduler.py` | 登记后台任务（最多 64 个，`daily_life`、`expression_learn`、`media_refine` 同名单飞），把短时间内多次保存合成一次；聊天记录保存后，再交给统一记忆 |
| `store_base.py` | 带数据目录绑定的存储基类、JSON 保存，以及重置代际文件的读写和核对 |
| `constants.py` | 保存多个模块共用的限制和名称，以及默认的短应答和兜底文案 |

### `config/`

| 模块 | 负责什么 |
|---|---|
| `plugins/xiaoqing_chat/config/__init__.py` | 包说明，没有逻辑 |
| `plugins/xiaoqing_chat/config/config.py` | 行为配置的 Pydantic 模型、字段范围、跨字段限制、四条 route 的默认调用参数，以及行为文件、部署配置和人设卡的加载与合并 |
| `plugins/xiaoqing_chat/config/xiaoqing_config.json` | 随包的行为配置，只覆盖少数字段，见 [README 的行为配置](README.md#行为配置) |

### `llm/`：模型调用与回复依据

| 模块 | 负责什么 |
|---|---|
| `gateway.py` | 读取并修复模型返回的 JSON。通过 Core 的 AI capability 请求 route。固定了模型时只使用它，并读取返回内容。`LLMCallConfig` 保存采样、长度、超时和重试设置，用 `as_kwargs()` 交给请求；需要长文时增加长度和超时 |
| `prompt_builder.py` | 把人物资料、对话和图片摘要整理为回复提示词，写进提示词的对话最多取最近 20 条、1400 字。`addressed` 为假（群里没叫她、也不是接她话）时，当前这句写成她在旁边听到的，结尾写明接不接由她、不接只输出 `SKIP_TURN_MARK`（`[不接]`） |
| `postprocess.py` | 先去掉开头误带的“你：”或角色名前缀，再保留正文，按空行、句子、逗号和字数分成气泡。完整规则见 [README 的投递](README.md#投递)。`drop_lone_full_stops` 去掉 80 字以内的一条消息行尾的单个句号，聊天的每个气泡和办事的整段话都用它。在本地检查内容、地址、原话和不可读媒体，返回修正原因 |
| `decorations.py` | 用 `strip_junk_tail` 删除句尾垃圾词。`recently_decorated` 是配图和文字装饰共用的冷却：她在整份存档里最近 6 条发言有没有发过图、表情，或带过 emoji、句尾波浪号、括号动作；冷却中 `tame_decorations` 去掉这一条里的文字装饰。句尾当文字打出来的表情名称，在这一轮给了可发素材时换成内置表情的出站标记，没给时删掉；哪个通道都这样处理，通道发不了内置表情时，这个标记由 `resolve_outbound_marker` 对上这一轮候选里同名的一张或去掉。聊天回复和 agent 说给对方的话共用 |
| `communication_constraints.py` | 从原话里读出句数、字数要求（约、至少、至多）、给几个人各写几条这类受众和条目数量词，以及群里自己定义的词义 |
| `media_evidence.py` | 标记图片是否已经读取、哪里没有看清。`INBOUND_MEDIA_MARKER_RE` 找出图片标记，`marker_visible_speech` 取出图片里的台词 |

### `memory/`：记忆

| 模块 | 负责什么 |
|---|---|
| `client.py` | 读写统一记忆（`memory.record`、`recall`、`search`，超时分别是 8、1.5、2 秒）。按会话的重置代际保存待发送的操作，推送失败后留到下一次再推。每个会话推送时持有 `push_lock`；`Outbox.redact` 隐去等着推的事件和笔记操作里的凭据 |
| `memory.py` | 保存最近的 `StoredMessage`，每个会话一份 `{chat_id}.json`，上限 200 条。`MemoryStore.redact` 隐去已记下的消息里的凭据 |
| `ownership.py` | 绑定副账号时，在身份迁移事务里转移私聊历史、记忆队列、主动联系记录、表达、黑话和表情来源 |

### `life/`：生活连续性

| 模块 | 负责什么 |
|---|---|
| `daily_life.py` | 生成每天的小事（`ensure_today`）：把当天带浮动的作息切成时间表（`day_segments`），模型选每件事落在哪一段，钟点在段里抽并避开留着的两周用过的；和这两周写重了的几件交回去重写一次（`_echoes`）；失败后等一会儿再试。每件事带细节，可以带一条心境、动到一件手头的事。手头的事存在 `life/pursuits.json`：`due_today` 按日期抽出今天轮到的，`advance` 把一天里到某一刻为止动过的并进清单，`DailyLifeStore.pursuits` 给出此刻的进展，安排新的一天前 `fold_pursuits` 把昨天为止的存下。`today_block` 只给当天已经到时间的内容，`current_mood` 给出最近一件带心境的事留下的心境，被问到以前时才取前几天的 |
| `schedule.py` | 按 Core 时区显示时间。读取人设卡〔作息〕当天带浮动的安排（`PersonaCard.day_plan`），给出当前状态和今天的安排（`routine_day_plan`），被问到几点起、哪天有课时给整份作息（`routine_block`），计算插话和打字的系数（`routine_factor`） |
| `closing_guard.py` | 私聊双方都已经道别时，决定是否不再回复。认她那句是不是收尾前，先把对方在聊天记录里两个字以上的名字当称呼去掉 |
| `self_timeline.py` | 检查她说过的近况、打算、承诺和往事，决定保存多久、谁能看到。群里的近况、打算和往事可以共用；承诺和私聊内容只留在对应的会话。实际记录存在统一记忆，往事 `story` 保留 90 天到一年，单独读取 |
| `open_loops.py` | 定义群友未完话头和私聊里已经到时间的承诺（`OpenLoop.promise`），检查回复有没有问到，再生成提示。实际记录存在统一记忆，按说话人取出“顺便问”或“对方正在回答”；承诺只用“顺便问” |
| `extract.py` | 发送后用一次 `reasoning` 找出新的近况和未完话头。用 `memory.search` 读取旧记录（话头按说话人的主账号标识对上，带着各自的时间），检查类别、说话人、ID 和时间，再把新操作和未推送的消息一起交给 `memory.record`。同一件事改了时间时更新原来那条；别的会话记下的话头只给模型对照。承诺有时间时写入 `due_at`。办事回复使用 `source=agent`：不新增话头，只结掉已有记录；说话人在这个会话有排着的定时任务时，只有任务支持的承诺才保存。同一会话一次处理一条，提交前再检查重置代际 |
| `proactive.py` | 处理群聊主动开口；私聊和视频回话也会使用这里的起草、检查、发送前确认和结果处理。`within_active_hours` 判断一个会话此刻在不在当天的活跃时段里，起点由 `start_drift` 按日期和会话定出当天晚几分钟。分工见下文 |
| `proactive_private.py` | 选择一个有理由联系的私聊对象，并检查次数、安静窗口、冷却、间隔、上一条有没有回和对方是否忙。规则见 [README 的私聊里主动找你](README.md#私聊里主动找你) |
| `proactive_state.py` | 保存上次主动说了什么、别人怎么回应、节律，以及正在发送的消息占用了多少次数。状态见下文 |
| `push_log.py` | 把其他插件最近推送的文字和图片路径另存一份，每个会话最多 6 条，保留一天半。文字最多 3000 字；第一次要用配图时，通过 `vision` 写成文字并保存 |
| `online.py` | 用 `life.turn_context` 取网上经历、用语和表达，也取看完视频后要说的话；用 `sync_life_memes` 把梗图导入表情库。请求内容见下文 |
| `watch_requests.py` | 从文字和分享卡片里找到 B 站视频链接，把请求编号、人和会话记在 `life/watch_requests.json`。看完后，逐个确认对方仍在等（`waiting_for`），再借用主动开口的草稿、确认和结果处理。私聊占用每天次数，送达后由 `report_watched` 告诉网上生活 |

三个主动开口模块这样分工：

- `proactive.py` 的 `draft_contact` 起草前向 `marker_resolver.offered_media` 要素材，要到了才把配图说明和候选接在起草说明后面。`message_media` 决定附图：草稿说到的素材有可用的 `media.path` 就使用它；否则按草稿 `meme` 里的名字在这些候选里找。得到的媒体片段带着哈希、画面描述和情绪，放进 `Outgoing.media`，经 `reply_payload.media_segment` 排在文字后面；送达后 `_remember_said` 把它登记进媒体注册表、写进聊天记录，并记一次使用。
- 起草返回的 JSON 里，`offer_refs` 是说到的账本素材编号列表，`life_ref` 是说到的网上经历编号，都从 1 起，只认起草材料里出现过的（`parse_offer_refs`、`parse_life_ref`）。
- `Outgoing` 保存消息内容和发送前需要检查的条件。Core 经 `ScheduledDelivery.confirm` / `settle` 调用插件当前加载的版本（接口见插件开发指南的[发送前确认，发送后结算](../../docs/03-plugin-development.md#发送前确认发送后结算)）。`confirm_delivery` 查看开关、活跃时段、目标群、路由、会话代际、对方刚才有没有说话、账本素材、视频请求和每天次数（群聊另看两次间隔），再返回 `ticket`。Core 先把发送结果存盘再结算，结算回调暂时不可用时保留待处理记录，之后交给已加载插件的同名回调。`settle_delivery` 使用消息键保存历史和次数，重复处理时不会算两次，并报告账本素材和到期事项。
- `run_proactive` 可以只检查指定会话，`run_woken` 使用它执行高优检查。`begin_check` / `end_check` 防止两个任务同时处理同一会话。她睡着时整轮不开口；活跃时段由每个会话各自检查，群的沉寂期限当天放宽和活跃起点浮动同样多的分钟；她忙时只跳过私聊。高优检查不受她“忙”的限制，但睡觉和活跃时段仍会检查。
- `_run_deadline` 只用 Core 给这次回调剩下时间的 5/6（`_RUN_SHARE`），Core 不限时时用 240 秒。Core 超时会丢掉这次交出的全部消息，剩下的时间留给收集结果。草稿发送并结算之前不写任何记录，整批被丢掉时也不会留下等待时间。
- `proactive_private.py` 只找账本开着的人。对方忙不忙看 `companion.context` 的 `busy_now`，同一次得到的 `summary` 还会交给起草。
- 私聊分享的网上经历来自 `fetch_share_candidates`，再按人物页里的兴趣筛选，最多 3 件。草稿的 `due_ref` 表示提到到期的事，送达后才记为已问。交出的 `Outgoing` 必须检查账本、确认起草后对方没说话，并占用私聊次数。

`proactive_state.py` 保存在磁盘上的状态：

- 上次发送和尝试的时间、当天次数、最近 20 件分享过的网上经历。已送达但账本尚未确认的素材按 ID 保留，报告成功后移除。
- 节律表：按星期和小时统计消息数量（7 × 24 格），只记账本打开的会话。`proactive.enabled` 打开时，定时检查用 `count_rhythm` 重设名单；账本切换时，`count_rhythm_for` 马上增加或移除。新计数先放在内存，`schedule_proactive_state_flush` 过一小段时间再保存，关闭插件时也保存。`usual_hours` 只服务 `chat.rhythm`，算法见 [README 的判断你通常在不在](README.md#判断你通常在不在)。
- 占用的次数：`Outgoing.key`、确认时间，以及已经处理过的消息键。`reserve` 在确认时先写到磁盘；成功发送时，一次写入就把占用改成当天次数。`release` 移除占用；Core 重启后还能按保存的回执处理结果。

状态写盘失败时抛出错误，内存里的改动保留，下次整份写回时一并落盘；`reserve` 和发送结果结算要求确认已落盘，否则报错。`forget` 同时删除节律，写入失败也会抛出错误。群聊和私聊都直接使用完整范围键。

高优名单和正在检查的会话只放在内存。`wake` 在 `WAKE_DEBOUNCE_SECONDS`（5 分钟）内只记一次，正在检查时也不记录；`take_woken` 每次取走整份名单。

`online.py` 的契约：

- 请求不包含用户 ID 和群号。没有能力、功能关闭、超时、异常或返回格式错误时，都当作空结果。
- 群里会附上统一记忆提供的话题词。普通回复只用最近两三天的几项；主动开口取这个群仍记着的内容，最多 20 项。`xiaoqing_life` 用它认出哪些经历是听这个群聊到才去搜的，并在候选那一行里写明。
- 请求还会附上 `explained_terms`：本群已经确认，并在这一轮解释过的黑话。网上生活不再解释相同的词；还没确认的不算。
- `reply_plan` 先取网上内容，再把 `life_lines`（与当前话题有关的经历）和 `heart_notes`（每轮都使用的心得）分别加进 `life_block`。`shown_keys` 标出已经有细节的内容，用来去掉自我页里只引用它们的行。`slang_notes` 加到 `jargon_explanation`，`expression_hint` 排在群友的说法后面。
- `sync_life_memes` 按 `life/life_memes_cursor.json` 的位置，分页读取 `life.export_memes`。再用 `emoji_library.import_external_emoji` / `remove_external_emoji` 增加或删除梗图，只修改来源以 `life:` 开头的内容。梗图的名字和“什么时候发”存进索引的 `label`、`usage`，画面描述和图上的字合成 `description`。
- 对她说的话里有 B 站视频时，请求增加 `video_links` 和 `followup`。同一会话还在等的视频编号放进 `watch_ids`，每次最多 3 个。返回的 `watch.id` 只保存在聊天的 `watch_requests.json`，`watch_told` 则标记已经当场说过的内容。`agent_bridge` 先用 `mode=probe` 检查网上生活是否可用；可用时，这条消息不交给 agent。
- `scheduled_life_followups` 在她醒着时用 `mode=followups` 取结果；每个视频每次最多给两个人起草，确认发出后用 `mode=told` 更新。没人等或找不到请求人时，也直接告诉网上生活已经结束。消息用 Core 的 `reply` 方式发回 `watch_requests.json` 里的会话，不受定时任务的目标群限制。

### `expression/`：表达与黑话

| 模块 | 负责什么 |
|---|---|
| `bw_expression_learner.py` | 让模型从群友的发言里挑可以直接说出口的短说法，只收逐字出自所标那一句、不带名字的片段；按群友说过的条数记数，新学的和没审过的一批交给模型审核，被否决的不再学。审核通过、还没有向量的说法一次请求算完向量（最多 64 句），这一次没拿到的留到下一批 |
| `bw_expression_vectors.py` | 群友说法的语义向量。`embed_texts` 向 `embedding` 路由要单位向量，没配路由、等不到或请求失败时返回 `None` 并记 `expression.embed.unavailable`。`pack_vector` 把 512 维的向量压成存进说法记录的字符串：每个分量乘 127 取整成一个字节，再转 base64。`similarity` 算对方那句话的向量和一条存下的向量的余弦相似度 |
| `baseline_store.py` | 表达和黑话一起使用的保存方法。读取时记住已有的内容，写回时只更新这次改过的部分，再与磁盘上的新内容合并。清理会话失败就报错 |
| `bw_expression_store.py` | 保存群友的说法（`phrase`、`situation`、次数、审核状态和语义向量 `vector`）。几处同时修改一条记录时，按字段合并 |
| `bw_jargon_miner.py` | 模型提出新词条和释义、用法、情绪；每个词被群友说过几次、每次的前后一句由代码在每批发言里数出来。原句解释或更正过，或者说够 3 次、至少两段不重叠的用法能互相印证（模型明确说证据充分，引用至少两段，解释也不含糊），才把 `confirmed` 设为真；其他都先当候选 |
| `bw_jargon_store.py` | 保存每个会话的黑话。每条词条只在记下它的会话（`scope_chat_id`）里使用，回复、网上生活和 `/xc` 统计页都用这一条规则 |
| `bw_message_recorder.py` | 记录已经学到哪里（学习水位）。`extract_and_learn` 由 `turn_generation.ensure_user_message_recorded` 在每条群友新发言记下后起一个单飞的后台任务调用：水位之后群友的新发言够一批时，取到这条之前为止的一段交给两个学习器，学完推进水位。水位记的是消息时间，通道给的时间最多可以比本机时钟快 5 分钟（`MESSAGE_CLOCK_LEAD_SECONDS`）；水位比这还靠后时，按系统时钟被回拨过处理，回到零水位重新取一批 |

### `media/`：媒体

| 模块 | 负责什么 |
|---|---|
| `event_media.py` | 按原始顺序读取标准消息段里的 `image`、`sticker` 和 `emoji`，检查图片来源与大小，并借 `mention_text_segments` 把已命名的 `@` 换成文字 |
| `rendering.py` | 处理本地与已解析的媒体，复用识别结果，供聊天和表情库调用 |
| `event_media_analysis.py` | 用视觉模型看图，并补充梗图背景 |
| `sources.py` | 下载图片或经通道找回，也处理 data URL、base64 和允许读取的本地路径；检查大小并保存 |
| `loading.py` | 限制占用时间较长的图片任务，检查和读取文件，并处理动图 |
| `markers.py` | 生成 `[图片：…]` / `[表情包：…]`，判断描述是否有用，必要时使用简短描述。`normalize_emotion_tags` 只留 6 个字以内的情绪词，写成画面描述的标签不要 |
| `render_cache.py` | 按图片哈希把摘要存进 `media/render_cache.json`，最多 1000 条，淘汰最久没更新的 |
| `models.py` | 定义媒体类型、支持范围，以及提示词版本号 `MEDIA_ANALYSIS_PROMPT_VERSION` |
| `emoji_library.py` | 保存表情并限制谁能使用。看不出画面或没有情绪词的不收；库里有这样的条目时重新识图，仍不合格就移出索引 |
| `marker_resolver.py` | `offered_media` 决定这一轮给不给素材、给哪几份（`OfferedMedia`），冷却、频率和轮换只在这里管，聊天、办事和主动开口共用；`media_candidates_block` 写成候选清单；`resolve_marker` 只按名字在这些候选里找，返回可以直接写进消息的媒体片段。标记里连候选的括号说明一起抄来时，按括号前的名字对；“想发”后面多打的一个“表”字照样认。`resolve_outbound_marker` 是聊天回复和办事回复共用的入口，并记 `reply.media` |
| `stickers.py` | 把收到的内置表情写成名字；`load_common_stickers` 从通道目录里取能发的常用几个 |

---

## 框架入口

收到普通消息时，Core 会依次调用 `observe_message` 和 `handle_smalltalk`，后者才会真正生成回复。消息入口接收 Core 解析的 `PluginRequest` 和当次调用的上下文。六个定时任务的运行时间见 [README 的后台定时任务](README.md#后台定时任务)。

| 入口 | 谁调用 | 做什么 |
|---|---|---|
| `init(context)` | PluginManager | 允许后台任务，连接所有 store，并读取媒体记录 |
| `handle(request, context)` | Router | 处理 `/xc`；普通文字交给 `handle_smalltalk`，使用直接回复（`force_reason=command`）。`/channel` 交给 `handle_channel` |
| `observe_message(request, context)` | Dispatcher | 把收到的文字和原始片段写进聊天记录；命令、屏蔽词和关闭聊天时不记 |
| `handle_smalltalk(request, context)` | Dispatcher | 决定要不要回复，再生成和发送消息 |
| `call_bot_name_only(request, context)` | Core | 只叫名字或只 `@` 她时返回短应答，不调用模型（由 `handlers.py` 导出） |
| `observe_outgoing_action(payload, context)` | Core service | `payload` 里有 `action` 和 `source_plugin`。把其他插件以她的名义发送的消息写进聊天。本插件的回复由发送回执保存，这里会跳过。敏感内容也不保存 |
| `scheduled_daily_life(context)` | `xiaoqing_chat.daily_life` | 准备当天的小事；关闭 `life.enable_daily_life` 时停止 |
| `scheduled_life_memes(context)` | `xiaoqing_chat.life_memes` | 从 `xiaoqing_life` 同步梗图；关闭 `life.enable_life_memes` 或没有能力时停止 |
| `scheduled_memory_sync(context)` | `xiaoqing_chat.memory_sync` | 把还没交给统一记忆的消息和笔记操作补上 |
| `scheduled_proactive(context)` | `xiaoqing_chat.proactive`，发往目标群 | 检查群聊和私聊主动开口。私聊只找 `xiaoqing_companion` 中开着账本的人；关闭 `proactive.enabled` 时停止 |
| `scheduled_urgent_proactive(context)` | `xiaoqing_chat.urgent_proactive`，发往目标群 | 用 `run_woken` 检查 `urgent_offer` 记下的会话，后面的步骤与 `scheduled_proactive` 相同。仍检查睡觉、活跃时段、次数和间隔，但不受她忙的限制；没有需要检查的会话时马上结束 |
| `scheduled_life_followups(context)` | `xiaoqing_chat.life_followups`，使用 `reply` 方式发送 | 她醒着时，把看完视频的结果发回请求视频的会话；关闭 `life.enable_watch_requests` 时停止 |
| `confirm_delivery(payload, context)` | Core（`ScheduledDelivery.confirm`） | 在三个定时消息任务真正发送前再检查一次，由插件当前加载的版本处理；允许发送时返回票据 |
| `settle_delivery(payload, delivered, message_ids, ticket, context)` | Core（`ScheduledDelivery.settle`） | 根据发送结果保存记录、更新素材，必要时使用票据放开素材 |
| `forget(scope, context)` | Core（`plugin.json` 的 `forget`） | 重置一个会话。先取消还没保存的任务，再使用会话锁调用 `commands.reset_chat_session` |
| `migrate_owner(migration, *, context)` | Core（`plugin.json` 的 `owner_data`） | 绑定副账号时把副账号的数据并入主账号，实现在 `memory/ownership.py` |
| `read_history(payload, context)` | Core service `chat.history`（`xiaoqing_agent`） | 给 agent 的 `chat_history` 查看调用者所在的会话（由 `chat_history.py` 提供） |
| `finish_text(payload, context)` | Core service `chat.finish_text`（`xiaoqing_agent`） | agent 主动发出的话走聊天回复的收尾：`{"text"}` → `{"text"}`（由 `agent_bridge.py` 提供） |
| `redact_messages(payload, context)` | Core service `chat.redact`（`xiaoqing_agent`） | 把调用者所在会话聊天记录里出现的 `payload["values"]` 隐去并落盘，没有返回值；每个值至少 `MIN_REDACT_CHARS` 个字符，否则抛出 `ValueError`。隐去时持有这个会话的推送锁，等着推给统一记忆的事件和笔记操作里的同样的值一并隐去，之后推出去的都是隐去后的内容（由 `agent_bridge.py` 提供） |
| `rhythm(payload, context)` | Core service `chat.rhythm`（`xiaoqing_companion`） | 返回调用者所在会话的消息数和常在时间：`{"messages", "hours"}` |
| `ledger_switched(payload, context)` | Core service `chat.ledger_switched`（`xiaoqing_companion`） | 根据 `payload["scope"]` 和 `payload["on"]` 马上开始或停止记录节律，保留已有的数据 |
| `urgent_offer(payload, context)` | Core service `chat.urgent_offer`（`xiaoqing_companion`） | 把 `payload["scope"]` 加入高优名单并马上返回；`payload["offer_id"]` 用于日志，同一会话 5 分钟内只加入一次 |
| `day(payload, context)` | Core service `chat.day`（`xiaoqing_life`，每次上网和写日记前） | 返回她 `payload["day"]` 这一天到此刻为止已经发生的小事和手头的事此刻的进展：`{"events": [{"at", "text", "detail"}], "pursuits": [{"name", "progress"}]}` |
| `shutdown(context)` | PluginManager | 停止新任务，保存数据，取消后台工作并等待它们结束 |

---

## 单轮数据流

阿梨在群里发：“小青，帮我记一下”。代码按下面的顺序处理：

1. `observe_message` 把这句话写进聊天记录（`ensure_user_message_recorded`），期间图片经 `build_effective_user_text` 变成 `[图片：…]` 摘要。屏蔽词、`/xc` 命令和关闭聊天时不记。
2. `handle_smalltalk` 进入 `_maybe_reply_smalltalk`。`HandlerContext.from_event` 取配置快照、状态和 AI route 句柄；`_prepare_smalltalk_turn` 依次做屏蔽词检查、长空档清理、`_resolve_attention`（`decide_attention`，还有上一条让出来的 `continued`）、私聊收尾沉默、作息系数、今天的小事还没安排时在后台 `plan_today`、`_group_audience` 和 `decide_reply`。没有叫她、概率没抽中时在这里返回，日志是 `smalltalk.no_reply`。
3. 通过后得到 `SmalltalkTurn`。`_yields_to_follow_up` 发现同一个人后面还有排着的聊天消息，就记下这一条、把话和“在跟她说”的状态留给下一轮，这一轮不回。
4. `answer_with_agent_or_chat` 在装了 agent 且 `forced` 时，同时启动 agent 的判断（`_decide`）和聊天生成（`_reply_with_chat`）。agent 要办事就丢弃聊天生成，由 `_act` 接手：先把这句话登记进聊天记录，再让 agent 动手，回复经 `finish_agent_text` 收尾后发出；失败时回到聊天。
5. `_reply_with_chat` 先经 `GenerationLimiter.admit` 排进生成名额，再进 `generate_smalltalk_turn`：在会话锁内登记用户消息、记下会话代际，锁外调用 `generate_reply_draft`。
6. `generate_reply_draft` 用 `prepare_reply_generation` 汇集本轮材料（统一记忆的 `recall`、近期对话、人设、网上生活、表达和黑话、反应规则、可发素材），然后最多两次：构造提示词，请求 `chat`（数值题且没固定模型时请求 `reasoning`），`finish_reply_text` 收尾（清理句尾垃圾词和装饰，这一轮给了可发素材、也就是 `ReplyGenerationPlan.media` 不为空时解析 `[想发…]` 标记、没给时只去掉，`process_llm_response` 分成气泡），`check_reply` 核对依据。第一次没通过就把原因加进提示词再生成一次；第二次仍没通过，被叫到时返回 `MISSING_EVIDENCE_REPLY`。抽签放行的群消息走到这里时，模型可以只回 `SKIP_TURN_MARK`，这一轮就此结束。每次模型返回后都核对本轮有没有作废。
7. 生成比 agent 的判断先完成时，要等判断出来：agent 要接手就不发聊天回复。
8. `finalize_smalltalk_turn` 再检查一次是否作废，把媒体部件登记进注册表，`build_reply_payload_from_parts` 排出各个气泡，按作息和 `humanize` 等发送前的延迟，`_confirm_delivery_context` 再核对连续来信、会话代际和目标消息窗口，必要时让第一个气泡引用原话。
9. 中间的气泡由 `_send_smalltalk_intermediate_batches` 逐个发送，各自领 `_ReplyBubbles` 的一张回执，气泡之间按 `humanize` 停顿。最后一个气泡包成 `DeliverySegments` 返回给 Core。
10. 回执回调汇总到 `_ReplyBubbles._settle`：确认发出或结果未知的气泡进入 `record_bot_reply`（写聊天记录、`schedule_memory_persist` 防抖落盘并推给统一记忆、更新回复频率），再启动后台的 `spawn_post_reply_tasks`（记忆取用和未完话头结算、生活记录抽取）和素材使用记录，最后记 `smalltalk.done`。一个都没发出时回滚，不写记录。

私聊和 `/xc` 走同样的流程，区别只在第 2 步直接 `forced`，不看概率和频率。定时的主动开口、视频回话没有第 1 到 7 步，由 `life/proactive.py` 起草，经 `ScheduledDelivery` 交给 Core，发送前后分别走 `confirm_delivery` 和 `settle_delivery`。

---

## 多模态管线

### 入站

收到图片后，先由 `media/event_media.py` 检查来源，再按原来的顺序处理 `image`、`sticker` 和 `emoji` 这些媒体段；`@` 由 `chat_event.py` 换成展示名，引用由 `chat_event.py` 和 `handlers.py` 判断。

1. `media/sources.py` 从事件 URL、data URL、base64 或允许的本地路径取文件。链接失效时，通过 `channel_media` 使用 `get_message` / `get_image` 找回；有多个附件时，再用文件标识对应。
2. `media/loading.py` 检查大小、像素和动图帧数，再读取或处理图片。
3. `media/event_media_analysis.py` 用 `vision` 写摘要；梗图可能另请求一次背景说明。
4. `media/render_cache.py` 按图片哈希保存摘要。`MEDIA_ANALYSIS_PROMPT_VERSION` 升高后，来自模型的旧摘要在视觉可用时重新生成；兜底摘要在视觉可用时总是重试。

图片受文件大小、像素、动图帧数、等待时间、重试次数和下载目录大小限制。表情包由 `emoji_library` 按可见范围分别保存，相似图片用感知哈希合并。`media_registry` 在聊天中保存简短的引用；旧消息不在提示词里时，后面仍能通过摘要找到图片。

### 出站

`media/marker_resolver.py` 的 `offered_media` 决定这一轮摆不摆素材：对方要表情或要图时摆；否则要过了 `decorations.recently_decorated` 的冷却，再按 `media.offer_probability` 抽中才摆。摆的时候 `media_candidates_block` 列出候选，`prompt_builder.outbound_media_prompt` 把配图的说明、候选里有的几类标记写法和候选写进聊天的系统提示；agent 接手的一轮由 `agent_bridge` 把同一段附在 `style_note` 后面；主动开口的配图判断用同一条 `MEDIA_FIT_RULE`。

`marker_resolver.resolve_outbound_marker` 处理 `[想发表情:…]`、`[想发内置表情:…]` 和 `[想发图片:…]`：只在这一轮摆出的素材里按名字找，没摆或找不到就只删掉标记。`reply_payload.py` 再按顺序准备消息，最后由 `reply_media.py` 给送达的表情包记一次使用。聊天回复和办事的当轮回复都经 `reply_generator.finish_reply_text` 走到这个入口，后台结果和定时回报经 `chat.finish_text` 只留文字。办事的当轮回复收尾后没有任何可发的内容时，这一轮不发，并经 `agent.report_delivery` 告诉 agent 没送达；agent 那边会先给只有表情标记的回复补一句话，所以平时走不到这里。

---

## 状态与持久化

### 进程内状态（`runtime_state.py`）

下面这些状态只在内存里。Bot 重启后，都会重新开始：

- 每个会话的统计、锁、最近回复时间、连续次数和暂停时间。
- 当前会话和全局使用的模型选择。
- 正在补充图片信息、学习聊天或等待保存的后台任务。
- `GenerationLimiter`，负责限制同时生成的数量。

### 持久化

大部分需要跨重启保存的状态使用 `StoreBase`。`runtime_state.py` 把它们都连接到 `context.data_dir`，文件布局见 [README 的运行数据](README.md#运行数据)。JSON 先写临时文件再替换，不会写到一半。`io_persist_debounce_seconds` 决定把短时间内多次保存合在一起时要等待多久。

| 要保证什么 | 代码怎样处理 |
|---|---|
| 聊天里的 `mN` 编号 | 第一次分配时，从历史里找到最大的 `mN`。重启、长时间没聊天或缓存清空后，都从后面继续编号 |
| 消息编号 | 收到发送结果时，把所有 ID 一起保存。`message_id` 是第一条，其他放进 `extra_message_ids`，之后不补写。别人引用任意一条，都能找到对应的回复 |
| 同一会话按顺序修改 | 每个会话一把锁，保存在 `ChatRuntimeState.chat_locks`，进程运行期间不淘汰 |
| 重置后不写回旧内容 | 重置先清聊天历史并更新会话代际，再清除该会话的学习记录、统一记忆推送队列、主动消息和视频回话记录 |
| 重置真的清掉当前会话的数据 | 共用文件去掉这个会话的条目后整份写回；任何删除或写入失败都会报错，让 Core 再试 |
| 重置怎样开始 | `/xc reset` 先由 `commands.py` 通过 `capabilities.scope_forget` 通知 Core，再调用每个插件的 `forget`。本插件从 `main.forget` 进入上面的过程。统一记忆、账本、论文反馈、作者身份，agent 在这个会话的任务、执行记录、办事会话和工作目录，以及使用的 Codex 会话，都由对应插件清理。私聊还要清待批准项、免问清单和用户定时任务，定时任务由 Core 清理。没清成的插件会写进回复，没加载但存过数据的只显示数量；它们稍后由 Core 处理。既没加载、也没存过数据的插件直接略过，代码在 `core/app/plugin_context.py` |
| 两边同时修改表达或黑话 | 读取时记住已有的内容，保存时只合并这次的改动，保留磁盘上别人的新内容 |
| 同时更新表情库 | 添加素材和使用次数时持有索引锁。花时间的分析在锁外进行；写回前检查已有内容，只更新改过的部分 |
| 长时间空档 | 超过 `memory.conversation_idle_gap_seconds` 时从最近一段聊天提取上下文，原始历史保留 |

### 关闭

关闭小青时，Core 停止接收新的插件调用，并在关闭时限内等待清理。插件加载与卸载见 `core/runtime/plugin_manager.py`。

`shutdown()` 先停止接收后台任务，并保存当前内容；再取消仍在运行的任务，最多等它们 2 秒。都结束后，再保存一次最后的变化。仍有任务没停下时，会抛出 `TimeoutError`，Core 记录关闭失败。Core 的所有插件共用关闭时间，所以不能一直等待后台工作。

---

## 配置生命周期

| 从哪里读取 | 放什么 |
|---|---|
| `config/config.json` → `bot_name` | 她的名字 |
| `config/config.json` → `ai.routes` | 各项模型任务用的模型：全局的 `chat`、`reasoning`、`vision`、`embedding`，或只给聊天用的 `xiaoqing_chat.<route>` |
| `config/config.json` → `plugins.xiaoqing_chat` | 聊天行为设置在这个部署里的覆盖值，以及 `/xc model` 的短名称 `ai.model_aliases` |
| `plugins/xiaoqing_chat/config/xiaoqing_config.json` | 随包的聊天行为覆盖值。代码默认值、此文件和部署配置依次生效，部署配置优先 |
| `core/persona.md`（或 `personality.persona_file`、顶层 `persona_file`） | 人设卡：事实、说话方式、例子和心情 |
| `config/secrets.json` | 模型服务的 API Key |

Core 只在启动时读 `config/config.json`，配置快照的版本只在写入密钥时变化。`chat_runtime.load_runtime` 在每条消息进来时检查这个版本、`xiaoqing_config.json` 和人设卡文件的修改时间，有变化才重新加载，所以改行为文件和人设卡不用重启。`plugins/xiaoqing_chat/config/config.py` 还会检查字段范围和互相矛盾的设置，比如单个会话或用户同时生成的数量不能超过全局限制。新配置有错时，继续使用上一份；第一次加载就失败，则不能继续。正在回答的一轮继续使用自己的快照。

人设卡保存在 `PersonalityConfig.card`。没有标记的事实会给聊天和表达学习使用。写回复时，人物事实放在系统提示词开头，标记为〔聊天〕的内容放在末尾，靠近最近的对话。agent 使用人物事实和〔办事〕内容。

人设卡使用 `{{name}}` 表示名字，取文字时换成当前的 `bot_name`，因此不用写死。历史里的她保存成 `assistant`，显示时使用现在的名字。

---

## 错误与日志

读文件、转换数据等已知错误，会在发生的模块里处理。模型服务、Core 能力、图片处理、后台任务和插件启停是隔离边界：意外错误会记录成脱敏的类型，再按功能停止或使用已有方案。

聊天途中没有处理的错误，包括 route 里的模型都失败，都交给 `handlers._reply_after_failure`。它用 `log_public_error` 记录 `public_error`，不会把“操作失败：…”发进聊天。没人叫她时不说话；私聊或明确叫她时，会说一句“卡了”之类的话，同一会话 10 分钟内只说一次。

每个模块用 `logging.getLogger(__name__)` 取得 logger，再用 `LogEvent(<步骤名>, chat_id=…, …)` 记 INFO。没有单独的开关。读图失败、换到其他模型服务、agent 出错后继续聊天等情况记 WARNING。日志显示步骤名、原因码和用时，账号、群号、`chat_id`、消息正文、回复、提示词和 URL 都写成 `<redacted>`。异常记录类型和位置，不记录异常原文。

需要查看发给模型的提示词时，打开 DEBUG 级的 `reply.prompt`，里面只有角色和顺序。各步骤用时在生成和投递阶段记录，并在 `smalltalk.done` 里写成 `timings.<阶段>`；整轮用时是 `elapsed_s`。

常用步骤：

| 步骤 | 含义 |
|---|---|
| `smalltalk.recv` | 收到消息，以及是不是在叫她 |
| `smalltalk.no_reply` | 没通过频率或概率检查；可能包含 `reason_code`、概率和抽到的数 |
| `smalltalk.ignore` / `smalltalk.closing_silence` | 命中屏蔽词 / 私聊双方已经道别 |
| `smalltalk.yield_to_follow_up` | 同一个人还在继续发，这条先不回复 |
| `reply.skip` | 群里没叫她的一句，她起草时决定不接 |
| `smalltalk.stale.drop` | 要接的消息已经隔得太远或找不到、会话重置，或者对方继续发了新消息（`reason_code=sender_continued`） |
| `smalltalk.agent.decided` / `declined` / `handled` / `question_withheld` | agent 决定接手 / 不接手 / 已返回本轮结果 / 对方已经回答，所以不再提问 |
| `smalltalk.generation_limited` | 没有生成名额 |

---

## 扩展位置

修改前，先找到真正负责这件事的模块：

| 你要改什么 | 从哪里看 |
|---|---|
| 什么时候算在叫她 | `chat_event.py`、`handlers._resolve_attention` |
| 哪些消息没有实际内容 | `frequency_control.py` |
| 怎样算叫她名字 | `chat_event.py` |
| 连续消息怎样等完再答 | `follow_ups.py` |
| 回复频率和插话概率 | `frequency_control.py` |
| 写回复时使用什么内容 | `context_builder.py`、`reply_plan.py`、`llm/prompt_builder.py` |
| 她的性格和说话方式 | `core/persona.md`（默认人设卡）、`core/sdk/persona.py`、`plugins/xiaoqing_chat/config/config.py` 的 `PersonalityConfig` |
| 草稿与依据检查 | `reply_generator.py`、`llm/postprocess.py` |
| 收到图片后怎样处理 | `media/event_media.py`、`media/sources.py`、`media/event_media_analysis.py` |
| 怎样选择并发送图片 | `media/marker_resolver.py`、`reply_payload.py` |
| 聊天怎样使用长期记忆 | `memory/client.py`；保存和整理在 `plugins/xiaoqing_memory/` |
| 怎样学表达和黑话 | `expression/` |
| 主动开口和视频回话 | `life/proactive.py`、`life/proactive_private.py`、`life/watch_requests.py` |
| 数据怎样保存和恢复 | `store_base.py` |

新增或修改功能时，在 `tests/plugins/xiaoqing_chat/` 对应的测试文件里验证行为。会经过收消息、生成和发送几个阶段的，用 `handle_smalltalk()` 或真实模型评测。改动保存方式时，还要检查损坏数据、同时写入和重启后的结果。命令和验收步骤见下一节。

---

## 测试与验收

这一节给要改动或发布聊天插件的人：先跑不连真实服务的自动化测试，再用隔离实例做真实环境验收。命令的完整清单和配置见 [README](README.md)，这里只写验收时要看什么。

### 自动化测试

在项目根目录运行聊天插件和评测脚本的测试：

```bash
python -m pytest -q tests/plugins/xiaoqing_chat tests/tooling/test_chat_eval.py
```

这些测试使用模型替身、临时数据目录和模拟通道，不连接真实模型和消息通道，不产生模型费用。`tests/plugins/xiaoqing_chat/` 覆盖命令与权限、群聊召唤与参与、agent 衔接、媒体读入与发出、气泡投递与回执、统一记忆推送、每日生活、主动开口、视频请求和会话重置；`tests/tooling/test_chat_eval.py` 在回环 HTTP 上检查评测脚本的采样、本地评阅、模型评语和退出码。看到 `passed` 且没有失败，就说明自动化测试通过。

Core 的命令路由冒烟 `scripts/run_command_matrix.py` 不加载本插件，用法见[高级主题的本地验收](../../docs/07-advanced.md#本地验收)。

### 真实模型评测

`scripts/chat_eval` 向一个已启动的隔离实例发合成消息，保存实际回复并评阅。实例要打开通道的 HTTP 入站服务器（OneBot 通道的 `enable_inbound_server`），评测脚本把事件 POST 到它的 `/event`，请求头带 `X-XiaoQing-Response-Mode: actions`，让回复动作直接放在 HTTP 响应里。

```bash
python -m scripts.chat_eval run --endpoint http://127.0.0.1:12000/event --out-dir <结果目录>
python -m scripts.chat_eval judge <结果目录>
```

| 参数 | 适用 | 说明 |
|---|---|---|
| `--endpoint` | `run`，必填 | 隔离实例的 HTTP `/event` 地址 |
| `--out-dir` | `run`，必填 | 结果目录。里面已经有 `transcript.jsonl` 时拒绝运行，所以每次用新目录 |
| `--user-id`、`--group-id` | `run` | 测试用户号和群号。没给时取 1 亿到 9 亿之间的一个随机数作用户号，群号是这个数加 1，避免撞上 Core 的消息去重 |
| `--timeout` | `run` | 单轮请求时限，默认 120 秒，必须是有限正数 |
| `path` | `judge`，必填 | `transcript.jsonl` 或含它的目录，用来重新评阅已保存的记录 |
| `--judge-url`、`--model` | `run`、`judge` | 评审模型的 OpenAI 兼容 `chat/completions` 完整地址和模型名，必须成对给出，不给时只做本地检查 |

两个环境变量：实例配了入站令牌时，用 `XIAOQING_EVAL_TOKEN` 提供，脚本把它放进 `Authorization: Bearer`；评审模型的密钥用 `XIAOQING_EVAL_JUDGE_KEY` 提供。

`run` 发四条消息：两轮私聊，群里一条点名她的话和一条对别人说的话。私聊和点名她的话期望有回复，对别人说的话只记录、不检查。逐轮记录写进 `transcript.jsonl`，评阅写进同目录的 `report.md`。采样中途出错时，已有的记录留在 `transcript.partial`，不能直接评阅。本地检查会报告：期望回复却没有回复，期望静默却回复了，所有回复都是兜底文案，以及评审模型判定未通过。退出码 0 表示评阅通过，1 表示报告里列出了问题，2 表示参数、输入或请求出错。

### 隔离实例

> [!WARNING]
> 只能使用专用测试账号、测试群和隔离的数据目录。`main.py --root <测试目录>` 从 `<测试目录>/config/` 读配置，日志写到 `<测试目录>/logs/`，相对的 `data_root` 从测试目录算起，但绝对的 `data_root` 不跟随 `--root`。复制来的配置如果写着正式数据的绝对路径，测试就会改动正式数据。真实环境验收和 `chat_eval` 都会调用外部模型服务，可能产生费用。

启动前逐项完成：

1. 单独检出一份代码，在这份代码里启动。`--root` 不隔离 `plugins/xiaoqing_chat/config/` 里的行为配置和人设卡。
2. 在代码外建测试目录，把要发布的配置复制到它的 `config/config.json`，另备测试用的 `config/secrets.json`，不放正式账号或正式机器人的密钥。
3. 把 `data_root` 写成测试目录下 `data` 的绝对路径，或者保留相对的 `"data"`，或者删掉这个键。不能写 `null`，它通不过配置检查。
4. 其他插件的工作目录、凭证路径和外部服务，以及测试 Bot 的通道地址、监听端口和 `default_group_ids`，都换成测试设置。连上通道时，Core 会向 `default_group_ids` 里的群发上线通知。
5. 根据最终配置再确认一次数据会写到哪里。最终数据目录不在测试目录里，或者还有路径没确认，就不要启动。

然后执行 `python main.py --root <测试目录绝对路径>`。后面测试重启时使用同一条命令。

### 真实环境验收检查表

下表按顺序检查。每一项记下命令、结果和证据，没执行的写“未验证”。发现数据串到别的会话、密钥泄露、权限越界、已生成的回复无法发送或所有模型都不能用，就不要发布。报告放在 `test_reports/` 下，这个目录不会提交到仓库。

| 检查什么 | 怎么做 | 应看到 |
|---|---|---|
| 启动 | 用隔离实例启动，等插件加载完 | 日志里 `xiaoqing_chat` 已加载，通道已连接，HTTP 和 WS 监听地址符合测试设置 |
| 事件基线 | 通过 HTTP 或 WS 各发一条私聊和群聊消息，再重发同一个 `message_id` | 用同一个 request ID 能查到 Core 收到、路由、发给通道的动作和回执；重复的 `message_id` 被去重，不多回复也不多写记录 |
| 帮助与参数错误 | `/xc help`、`/xc 帮助`、`/xc help extra`、`/xc stats extra`、`/xc` 后面写一句普通的话 | 前两条结果相同；`help extra` 和 `stats extra` 提示用法；最后一条当作聊天内容直接回复 |
| 权限 | 普通成员、群管理员、群主和 Bot 管理员分别试 `/xc model`、`/xc model <名称>`、`/xc model global <名称>`、`/xc reset confirm`、`/channel groups` | `model` 和 `reset confirm` 普通成员被拒，私聊里 `model` 只有 Bot 管理员能用；`model global` 只有 Bot 管理员；`reset confirm` 只能在群里用；`/channel` 只在 Bot 管理员的私聊里可用 |
| 模型切换 | `/xc model <名称>` 后分别触发日常聊天、数值题和看图；再试 `/xc model default`、`/xc model global default`、不认识的名称 | 当前会话固定用这个模型，其他会话不变；数值题在没固定模型时走 `reasoning`；不认识的名称会列出可用的；重启后回到配置的顺序 |
| 会话重置 | 先准备聊天、统一记忆、表达和黑话，再试私聊 `/xc reset`、群里 `/xc reset` 和 `/xc reset confirm` | 私聊立刻清理；群里先提示确认，确认后才清；其他会话不受影响；`/mem status` 看到这个会话的记忆已清空 |
| 重置失败的提示 | 让统一记忆停止后重置，再让它恢复 | 回复写出没清成的插件名，已停止但存过数据的插件另起一行写个数；恢复后 Core 自动重试并清掉 |
| 消息段 | 发 `text`、`@`、引用（她、群友、不存在的消息）、内置表情、动态贴纸、图片（过大、动图、重复链接）和混合消息 | 文字顺序正确，图片摘要写进聊天记录，只有表情的群消息保持安静，每条默认只分析一张图 |
| 召唤 | 私聊、`/xc`、群里 `@` 她、叫名字、引用她、只 `@` 别人但写了她的名字、只喊名字 | 前几种在 `smalltalk.recv` 里 `forced=true`，`force_reason_code` 是 `private`、`command` 或 `addressed`；只 `@` 别人时名字不算；只喊名字得到 `bot_name_only_replies` 里的短句 |
| 连发 | 同一个人连发三条 | 前两条只记录（日志 `smalltalk.yield_to_follow_up`），最后一条的 `force_reason_code` 是 `continued`，只回复一次 |
| 普通群聊参与 | 固定随机数，试最小间隔、每分钟上限、连续冷却、点名别人、只有表情的消息和大家都能回答的问题；她回完一位群友后，分别让这位和另一位紧接着说一句 | `smalltalk.no_reply` 的 `reason_code` 依次是 `min_interval`、`max_replies_per_minute`、`continuous_cooldown`、`addressed_elsewhere`、`low_information` 和 `probability`；通过的是 `allowed` 或 `follows_own_reply`，只有她刚回的那位得到 `follows_own_reply`；通过的轮次也可能以 `reply.skip` 结束，不发消息 |
| 生成上限 | 让多人、多个会话同时触发生成 | 超过生成并发或每日次数上限时，明确叫她的得到“消息有点多，我缓一下再回”，没人叫她的保持安静；`smalltalk.generation_limited` 记下原因 |
| 回复依据 | 让她转述没有出处的网址和带引号的原话，制造空稿，发一张实际没有图的“截图” | 首稿被拒后，带着具体原因修正一次（`smalltalk.done` 的 `timings.regens`）；仍缺依据时，被叫到的回“这个细节我还不能确认。”，普通群聊安静；没有图时她说图没加载出来，不编画面 |
| 投递与记录 | 发多气泡回复，并在发送中途让通道失败 | 只有确认发出或结果未知的气泡进聊天记录，一个都没发出时不记；同一会话的下一轮能看到上一轮刚说的话 |
| 记忆 | 聊几句，`/mem status`，`/mem consolidate`，再用 `/xc memory <关键词>` 和 `/mem page`；私聊里说一件事，再让同一个人在群里发言；重启 | 消息已交给统一记忆；`/xc memory` 只看到当前会话能看的内容；私事不在群里提起；重启后已发出或结果未知的消息不重复推送 |
| 表达与黑话 | 让同一句话出现多次，再换到另一个群和私聊看 `/xc expression`、`/xc jargon` | 只在学到它的会话里出现；没确认的黑话标“待确认” |
| 模型和媒体故障 | 对 `chat`、`reasoning`、`vision` 分别让第一个模型超时、返回限流或服务端错误、鉴权失败、空内容、坏 JSON；再让图片下载超时、来源不允许、文件损坏、磁盘不足 | 按链换下一个模型，单次和总超时、重试次数生效；整条链失败时没人叫她就安静，被叫到或私聊说一句“卡了”，同一会话十分钟内只说一次；日志有 `public_error`；找不到素材时标记不留在消息里 |
| 隔离与日志 | 一个群里问另一个群的记忆、表达、黑话和图；看日志 | 看不到别的会话的内容；日志里账号、群号、`chat_id`、消息正文、回复、提示词、URL 和密钥都是 `<redacted>` |
| 存储与并发 | 停实例，在隔离数据目录里放半截 JSON；让重置和生成、重置和记忆保存同时发生，让回执晚到或重复 | 读到损坏的文件时报错，不当成空数据；没有丢消息、重复保存或一直占着的生成名额；重置后旧的后台任务不写回 |
| 关闭与重启 | 关闭隔离实例再重启 | 先保存再取消后台任务，最多等 2 秒，没结束的任务让关闭抛出 `TimeoutError`，日志有 `plugin.shutdown.*`；重启后状态恢复，已发出的消息不再发一次 |
| 拟人质量 | 跑 `chat_eval`，再用真人测试账号在群里聊：几个人快速聊天、两个群友互相说话、`@`、名字、引用和代词混用、图文混合、很久没聊后换话题、记住称呼和约定、数值与单位问题、没有依据的事实、多人同时说话 | 评阅报告通过；她在合适的时候参与，不替别人回答，认得清在跟谁说，不总在追问、复读或说出没有依据的事。自动评分通过但读起来不自然时，以真人读到的为准 |
