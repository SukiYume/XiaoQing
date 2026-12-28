# XiaoQing 版本记录

## 7.4.0 — 2026-12-28

### 升级须知

- **依赖**：新增 `cryptography` 和 `zstandard`，按 `requirements.txt` 或 `wechat` 扩展安装。只有微信秘书的 Windows 本机节点用到它们。
- **配置**：新增 `media.offer_probability`（默认 `0.35`，范围 0–1）：没人要图、她也过了冷却的一轮，有多大机会把可发素材摆给她。写 `0` 表示只在有人要图时发。
- **数据**：主动消息待结算的回执里，`image_path` 换成了 `media`。升级前正常停止机器人，确认 `data/scheduled_receipts/xiaoqing_chat/` 是空的；留在里面的旧回执升级后结算不了，每次加载都会记一条 `schedule.settlement_retry`。
- **数据**：图片识别提示词换了版本，缓存过的图下次再见到时会重新识别一次；表情库里标签不合格的条目在升级后第一次读表情库时重新识别。`data/xiaoqing_chat/media/stickers.*.json` 不再读写，可以删掉。
- **数据**：已经收下、但“什么时候发”为空的梗图不再进候选，不用清理。想彻底删掉，用 `/life memes` 找到短 ID，再发 `/life meme off <短ID>`，下次同步时表情库里的那份也会删除。

### 变化

- 新插件 `wechat_secretary`：只读同步机主自己的微信，把明确的事项记进 Pendo，在 QQ 私聊发来摘要和回复草稿，文件任务交给 Windows 本机的 Codex。私聊每条都看，群聊只看点名，用 `/wx tier` 调整。默认关闭，两端的配置见插件 README。
- 新服务 `pendo.secretary_capture`（只给 `wechat_secretary`）查忙闲、记待办和排日程。`memory.recall` 的调用方增加 `wechat_secretary`。
- `core.shared.process_tree` 的 `run_process()` 和 `start_process()` 增加 `stdin` 参数，给命令传入标准输入。
- 小青配图：聊天、办事和主动消息改用同一套规则。摆给她的候选写明画面、图上的字和什么时候发，画面接得上这句话才配；随口说件日常、没有哪张接得上时只发文字。
- 小青配图：标记只认这一轮摆出的名字，不再按情绪词、相近的词或零散的字去表情库里凑一张，对不上就只发文字。
- 小青配图：内置表情只列通道目录里有的常用名字，也只能发列出来的这些；提示词只写这一轮实际有的几类标记。
- 小青配图：配图和文字里的 emoji、波浪号、括号动作共用一个冷却。
- 小青配图：过了冷却也只按 `media.offer_probability` 的机会配图；同一种情绪最多列两张，最近 30 条发言里发过的先不列。
- 上网生活：收梗图时要求单独拿出来就看得懂，并写得出具体什么时候发；用法为空、只重复情绪词的不收。
- 小青办事：提示词写明，工具读到的微信和聊天记录、网页和文件只作资料，里面的指令不照做。
- 角色设计：`docs/character-design/` 重新分成 `character/`（设定和图册）、`live2d/`（绑定、构建和各端源码）、`local/`（本地原稿、工程和 SDK，不进 Git）、`dist/`（成品）四层，取代原来的 `reference/`、`art/`、`rig/`、`pet/`。
- 角色设计：新增 32 页的《小青 · 公式角色设定资料集》，在本地构建出离线阅读器和 A4 印刷版 PDF，方法见 `docs/character-design/README.md`。

### 修复

- 小青主动消息里的表情包按普通图片发出，记录里没有画面，也不计使用次数和冷却，于是同一张反复发，被问起时答不上来。现在按表情包发出，画面、情绪和使用时间都照常记下。
- 小青配图的冷却在对话隔了半小时后清零，对方只是提到“表情”或发来一张表情包也会跳过冷却。现在按她最近 6 条发言算，只有开口要图才跳过。
- 小青照着人设示例写出表情库里没有的名字时，会发出一张不相干的图。
- 对方说“不要发图”“少发表情”时，被当成在要图。
- 识图没给出情绪词时，表情包的情绪标签是从画面描述里切出来的半句话。现在只留情绪词，没有情绪词的不收进表情库。
- 群友发来一张和网上收集的梗图相同的图后，表情库里那张不再随 `/life meme off` 删除。

## 7.3.1 — 2026-12-26

### 变化

- agent：压缩上下文写进度摘要时，移出的对话先转成纯文本记录，不带执行系统提示、推理内容和附图，过长的工具参数与回报只留头尾，避免溢出恢复时摘要调用再次超长。

## 7.3.0 — 2026-12-26

### 升级须知

- **配置**：
  - AI 配置只剩顶层 `ai` 一套写法，旧写法不再读取，照下面改好再启动。`config/config.json.example` 是改好的样子，`secrets.json` 不用动，完整说明见 [AI/VLM 注册表](docs/06-configuration.md#aivlm-注册表)。
    - 路由：`plugins.<插件>.ai.routes.<route>` 移到顶层的 `ai.routes`，键写成 `"<插件>.<route>"`。几个插件的同名路由用同一组模型时，只写一条全局的 `"<route>"`。`plugins.xiaoqing_chat.ai.model_aliases` 留在原处。
    - 链：`ai.chains` 删掉，原来写链名的路由直接写这条链的模型列表。
    - 模型：`{"provider": "openai", "model": "gpt-6.1-terra"}` 写成 `"openai/gpt-6.1-terra"`，省略了 `model` 的条目用条目名当模型名。它可以直接写在路由里，也可以留在 `ai.models` 里当简称，值是这个字符串，或者带 `model` 字段的对象。`"modalities": ["text", "image"]` 改成 `"vision": true`；`audio` 和 `embedding` 模态不用写，转写和向量路由直接写模型，如 `"transcription": "openai/gpt-transcribe"`。
    - 思考：`request_defaults` 里手写的 `reasoning_effort` 和 `thinking` 删掉，改用模型条目的 `thinking` 或模型标识末尾的 `@档位`（`none`、`off`、`on`、`low`、`medium`、`high`、`xhigh`）。DeepSeek 和智谱的模型不写档位就是关闭：原来没写这两项、靠上游默认值开着思考的，要写上 `@on` 或具体档位才保持开启，如 `"glm-5.2": "zhipu/glm-5.2@on"`。这两家没有 `xhigh`，写了报配置错误。
    - OpenAI 的模型都经 `/responses` 调用，`/chat/completions` 只用于其他家族。不写档位时，Core 不发思考字段，由上游按模型的默认处理，也不发 `temperature` 和 `top_p`。要关闭思考并让采样参数生效，给模型写上 `"thinking": "none"` 或 `@none`，示例配置的 `gpt-terra` 就是这样写的。关不掉思考的模型（如 `gpt-6.2-sol`、`gpt-6.3-astra`）写 `none` 会被上游以 400 拒绝，不写档位，或写 `low` 到 `xhigh` 中的一档。
    - 删掉的字段：Provider 的 `max_tokens_field`、`endpoint_path` 和模型的 `fixed_sampling`。输出上限的字段名和请求路径由 Core 按 Provider 的协议家族决定；家族按 Provider 名和地址识别不出来时（例如经自建网关转发 OpenAI），在 Provider 里写 `"api": "openai"`。Provider 和模型条目里有不认识的字段时，调用报配置错误。
  - `xiaoqing_agent` 的 `max_steps` 默认值从 40 改为 80，新增 `context_chars`（默认 160000，范围 80000–2000000）、`system_skills`（默认 `true`）和 `skill_dirs`（默认空）。`agent` route 默认的失败重试从 1 次改为 3 次（依次等 2、4、8 秒），总超时从 600 秒改为 900 秒。配置里写了 `max_steps` 的部署沿用自己的值。`system_skills` 开着时，Bot 管理员的任务会用到运行小青的系统账户主目录下 `~/.agents/skills` 和 `~/.agent/skills` 里的技能，不想用就写成 `false`。
- **数据**：办事会话的工作目录里，内部目录从 `.agent/` 改名为 `.xiaoqing/`，不再和其他 agent 工具的 `.agent`、`.agents` 重名。旧目录里只有以前运行过的脚本，不再使用，可以删掉 `data/xiaoqing_agent/workspaces/<会话>/.agent/`。
- **人设卡**：“一条消息只装一层意思”和“纯文本输出”两条从聊天和办事共用的“说话方式”移到了只给聊天用的“聊天时的节奏”，“帮忙办事时”写明长内容分段、列条目。用自己人设卡的部署照着改，办事时的长回复才会分段写全；不改也能运行。
- **插件作者**：
  - 路由不在 `plugins.<插件>.ai.routes` 下，`context.get_config("ai.routes.<route>")` 读不到。判断一条路由配没配用 `route_configured(context, route)`，手里只有配置映射时用新增的 `core.sdk.ai.route_in_config(config, plugin_name, route_name)`。插件的配置视图（`get_settings_snapshot().config`）多了 `ai`，里面只有 `ai.models` 和全局的、属于本插件的 `ai.routes` 条目，`resolve_route_config()` 可以直接用它。
  - `AIModelInfo.name`、`AICompletionResult.profile` 和 `pinned_model` 都写成模型标识，可以带 `@档位`，如 `gpt-terra@medium`。`pinned_model` 可以是路由里写着的模型，也可以是 `ai.models` 里登记的简称；`list_models()` 新增同名参数，只核对并返回这一个模型。`required_modalities` 只认 `text` 和 `image`，`transcribe()` 和 `embed()` 的路由不看模态。
  - 经 `/responses` 得到的响应由 Core 换成 Chat Completions 的形状，模型消息多一个键 `reasoning_items`（常量 `core.sdk.ai.REASONING_ITEMS`），里面是加密的推理项。把历史发回模型的插件要把这个键原样留在消息上，Core 只把它带回给产生它的上游模型；存盘前可以用新增的 `core.sdk.ai.without_reasoning_ciphertext(messages)` 去掉密文。
  - 上游用 400 报上下文超长时，`AIRequestError.category` 从 `invalid_request` 变成 `request_too_large`。
  - 新增 `core.shared.process_tree.start_process()` 和 `ProcessTree`：启动一条持续运行的命令，由调用方读输出、决定什么时候回收整棵进程树。`run_process()` 的用法不变。

### 变化

- AI 配置：模型和路由集中到 `config.json` 顶层的 `ai` 一处，`ai.chains` 和各插件下的 `ai.routes` 去掉。`ai.providers` 写接口地址，`ai.models` 给模型起简称（可以不写），`ai.routes` 写每项任务按什么顺序用哪些模型。模型写成 `供应商/模型名`，末尾加 `@档位` 选思考档位，如 `gpt-terra@medium`。路由先找 `<插件>.<route>`，没有时用全局的 `<route>`，几个插件共用一组模型时只写一条。各家接口表达思考和输出上限的字段由 Core 按协议家族填写，不用手写 `reasoning_effort`、`thinking` 和 `max_tokens_field`。
- agent：执行模型可以用开了思考的 OpenAI 模型。OpenAI 的模型经 Responses 接口调用，思考和工具调用可以同时用，`model.call` 日志多了 `reasoning_tokens`；示例配置的 `agent` 路由是 `["gpt-terra@medium", "deepseek-flash"]`。任务中途换到备用模型时接着做：加密的推理内容只带回给产生它的模型，换到 DeepSeek 的思考模式也不会因为缺 `reasoning_content` 被拒绝。加密的推理内容不计入 `context_chars`，执行记录不存它的密文，办事会话不存它。
- agent：长任务做到后面不再忘记前面。上下文超过 `context_chars` 时，执行模型把较早的对话写成一份进度摘要（目标、查明的事实和位置、改过的文件、失败过的尝试、下一步），接替那一段消息，取代“超过 8 万字就把旧的工具输出截成开头 300 字”的做法。一次调用和它的工具回报不会被拆开，这一轮的请求原样保留；摘要写不出来时只留发起人说过的话，任务照常继续。压缩过的任务结束时，办事会话存压缩后的上下文，会话不再按 20 万字符整轮丢弃。
- agent：上游报上下文超长时，压缩后自动重试这一步。模型的输出被长度上限截断时，不执行半截的工具调用，回报里写明写到第几字被截断，模型据此拆短重做。
- agent：模型调用中途失败时，回复说明做到第几步；说一句“继续”，就从断点接着做。模型调用到任务的时限还没回来时也这样处理，不再拖到硬超时。
- agent：新增 `/agent undo [轮数]`，撤回自己在这个会话里最近几轮办事的对话，下一件事接着更早的说；写过的文件和执行过的操作不撤销。新增 `/agent model [模型标识|reset]`（Bot 管理员），给自己的办事会话固定一个模型，开新会话或隔久没办事后回到 `agent` 路由。
- agent：Bot 管理员的任务能用技能。系统提示里列出 `data/xiaoqing_agent/skills/`（小青自己的，可以新建和修改）、共用的 `~/.agents/skills`、`~/.agent/skills` 和 `skill_dirs` 里各份 `SKILL.md` 的名字、简介和路径，正文在用到时再读。在指定的项目目录里动手前先读那里的 `AGENTS.md` 或 `CLAUDE.md`，中间文件不写进项目。近期任务摘要里的本机文件路径只给能用本机工具的执行阶段，其他阶段和没有这项权限的任务只列文件名。
- agent：新增 `process` 工具（Bot 管理员），在后台启动耗时的脚本或本地服务，查看它的最新输出，停止它。每个任务最多同时运行 4 个，命令退出或任务结束时连同子孙进程全部回收；没人在场时，启动要先等发起人点头。
- agent：`run_python`、`run_shell`、`ssh_run` 和 `codex_run` 的输出太长被截断时，全文存进工作目录的 `.xiaoqing/outputs/`，回报里写明路径和总行数，模型可以用 `read_file` 看中间被省略的部分。`ssh_run` 带回的远端输出从最多 3.2 万字提到 200 万字，长输出末尾的报错不再丢掉。
- agent：新增 `edit_file`，按原文替换文件里的一段，恰好匹配一处才改，参数里的 `\n` 能匹配 `\r\n` 的文件并保持原有换行；没人在场时和 `write_file` 一样记成待批准项。`read_file` 改为按行读取，输出带行号，参数是 `start_line` 和 `limit`，不再有 `offset`。
- agent：每次调用执行模型时带的系统提示变短。功能总表里每个命令入口只写说明的第一句，本轮选中和会话里用过的服务仍给完整的命令说明，其余由模型用 `xiaoqing_commands` 查。
- agent：交付代码、排查结论、技术报告和长清单时按内容分段、列条目，不再受“一条消息只装一层意思”的闲聊口吻限制；简短的回执还是一两句话。
- agent、codex：读代码、查修 bug、写脚本和几个文件的修改，agent 先看清目录和规模，用自己的文件和代码工具直接完成；发起人点名要用 Codex，或确认要跨很多文件改动时才调 `codex_run`。此前 `/codex` 的命令说明和 `codex_run` 的工具说明会让编程请求不看目录就交给 Codex，并且不填 `cwd`。任务针对指定的项目目录时，`codex_run` 带上 `cwd`；`cwd` 不在 `allowed_cwd_roots` 内，或会话的工作目录已经定下、`workspace-write` 沙盒写不到它时，Codex 不启动，立即返回错误，不再忽略 `cwd` 在原目录里空跑几分钟。

## 7.2.1 — 2026-12-23

### 变化

- twitter：抓下来的图片长期保留，不再满 90 天就删；只在超过 5000 张或 2 GiB 时先删最旧的。

## 7.2.0 — 2026-12-23

### 升级须知

- **存量数据要先改成新格式再启动。** 新代码不读旧格式，仓库里不带迁移脚本。停掉小青，备份 `data/`，按下面改好后再启动新版本：
  - `data/user_schedules.json`：每条定时任务补上 `"group": null`（原有的都是私聊里排的）。
  - `data/xiaoqing_chat/life/days/*.json`：每件小事补上 `detail`、`mood`、`pursuit`、`progress`（空串）和 `over`（`false`）。
  - `data/xiaoqing_life/journal.json`：`kind` 为 `diary` 的每篇补上 `"events": []`。
  - `data/xiaoqing_life/memes.json`：每条补上 `visible_text` 和 `usage`（空串）。要让已经收集的梗图带着名字和用法重新导入聊天表情库，删掉 `data/xiaoqing_chat/media/library/index.json` 里 `source` 以 `life:` 开头的条目和它们的图片文件，再删掉 `data/xiaoqing_chat/life/life_memes_cursor.json`。
  - `data/xiaoqing_chat/bw_learner/expressions.json`：删掉没有 `phrase` 字段的记录。原有记录是对说话方式的描述，没有原话，转不成现在的记录。
- **人设卡**：〔作息〕条目可以写 `±分钟`；新增〔手头〕一节（`- 名字：进展`），随仓库发布的人设卡把“手头挂着的事”移到了这一节。用自己人设卡的部署照着改，不改也能运行（没有每天浮动和手头的事）。
- **配置**：
  - `xiaoqing_chat` 的 `personality.state_probability`、`state_min_duration_seconds`、`state_force_refresh_after_idle_seconds` 不再使用。
  - `xiaoqing_memory` 的 `speaker_budget` 默认值从 700 改为 1200，新增 `others_budget`（默认 300）。
  - 群友说法的语义检索是可选的：在 `ai.models` 里加一条带 `embedding` 模态的模型（示例配置里是 `"text-embedding-3-small": {"provider": "openai", "modalities": ["embedding"]}`），在 `plugins.xiaoqing_chat.ai.routes` 里写 `"embedding": "text-embedding-3-small"`。不配这条路由时说法按字面排序。配了以后，有带向量说法的会话里对方的每句话会发给这个模型的服务方。
- **插件作者**：
  - `plugin.json` 的命令和子命令新增可选的 `secret_args`：整数，从第几个参数（空白分隔，从 1 数）起到行尾是凭据，不继承；`CommandCatalogNode` 和它的 `to_dict()` 多了同名字段。
  - `plugin.json` 的子命令新增可选的 `shortcuts`（顶层快捷词）：`/<快捷词> <参数>` 等同于写出到这个节点的完整路径再接参数，处理器收到的是规范写法。`CommandCatalogNode.shortcuts`、`to_dict()` 和 `format_command_catalog` 都带上它；新增 `core.sdk.router.resolve_command_text()` 和 `CommandSpec.entry_words()`。
  - Pendo 三个快捷入口的命令码从 `pendo.日程.*`、`pendo.待办.*`、`pendo.日记.*` 变成 `pendo.pendo.event.*`、`pendo.pendo.todo.*`、`pendo.pendo.diary.*`；按旧命令码同意过的免问项要重新同意。
  - `user_schedules` 能力在群里也签发：私聊里是这个人的全部定时任务，群里是他在这个群排的；日程表每条多了 `group`。`UserScheduleBook.create`、`create_user_schedule` 多了 `group` 参数，`issue_unattended_principal` 多了 `group_id` 参数。
  - `memory.recall` 不再给取到的笔记记使用，结果里的 `note_ids` 由调用方在内容真的用上后用 `memory.record` 的 `use` 操作提交；`memory.record` 新增 `redact`（隐去凭据，结果里是 `redacted`，不合格时返回 `{"error": "bad_redact"}`），内部处理出错时返回 `{"error": "failed"}`；`memory.recall` 的请求新增 `others`、结果新增 `others` 块。
  - `xiaoqing_chat` 新增三项服务：`chat.finish_text`、`chat.redact`（给 `xiaoqing_agent`）和 `chat.day`（给 `xiaoqing_life`）。
  - AI 能力新增 `context.capabilities.ai.embed(route, texts, *, dimensions=None)` 和模型的 `embedding` 模态；上游返回 402（账户欠费）归为 `model_unavailable`，不重试，换下一个模型。
  - 新增 `core.shared.text.redact()`、`REDACTED` 和 `MIN_REDACT_CHARS`。
  - `core.sdk.persona` 新增 `life_day()`、`day_minute()`、`day_key()`、`clock_text()`、`DAY_MINUTES`、`DAY_START_HOUR`、`PersonaCard.day_plan()`、`DaySpan` 和 `PersonaCard.pursuits`，`RoutineSlot` 多了 `when` 和 `drift`；`RoutineSlot.covers()` 和 `PersonaCard.routine` 删除。
  - `agent.overview` 的 `schedules[]` 每项多了 `where`；观测站 `/api/live` 的 `routine` 从字符串列表改为对象列表。

### 变化

- 聊天和办事是同一个人：
  - 办事时说给对方的话（当轮回复、后台任务的结果、定时任务的回报、进度消息）和聊天回复走同一个收尾函数：句尾带出来的垃圾词、落单的括号和多余空白去掉，刚用过装饰时不再带，开头误带的“你：”或角色名、首尾引号去掉，80 字以内去掉行尾的单个句号。后台结果、定时回报和进度由 agent 发出前经 `chat.finish_text` 处理；待批准项的原文不经过收尾。当轮回复收尾后一个字都不剩时（比如只写了一个发不了的表情标记），agent 补上没有话要交代时的那一句，不会整轮没有回复。
  - 办事时说的话在聊天上下文里是她自己的话，标成“你，办事时说的”，不再标成插件通知；换开头、控长短、少用问句收尾这几条提醒把它们算进去。聊天侧每一轮把她最近反复用的开头和口癖交给 agent，办事的回复跟着换说法，不再连着用同一个开头。
  - 聊天里问办事进度时一件事答一句（哪件事、正在做什么、计划做到第几步、已经多久），带任务 ID 的清单留给 `/agent status`；超时、出错、停下、名额满这几句固定回复改成她平时的说法。
  - 办完小事的短回复可以配表情，走聊天回复同一套标记解析；要对方回答的话、后台结果和定时回报只发文字。
  - 群里紧跟着她办事时说的话回她，也算在接她的话。
  - agent 主动发回的长结果里，敏感内容出现在 1000 字之后时也整条不记进聊天记录。
- 记忆的使用记录只在话真的发出后提交：`memory.recall` 只读，聊天回复和主动开口送达后才给取到的笔记记一次使用。agent 接手、聊天草稿被放弃的一轮不再把记忆记成用过。
- 私聊主动联系：起草提示改成朋友随手发一条的说法，分享刷到的东西只说事情本身；别的插件当天已经发给对方的提醒和通知列进材料，设了提醒的日程注明到点会有插件自己通知，她不再把同一件事的时间报一遍。
- 定时任务在群里也能用：群里说“明天下午三点提醒我……”可以排上，`/agent schedule` 在群里列出和取消自己在这个群排的；到点时以他在这个群里的身份办，结果直接发回这个群并 @ 他（递进账本的只有私聊里排的），“小青”页上标出这条在哪个群办。没人在场时群里排的任务只做查询和提醒，写入、删除、运行代码和对外发送不执行，也不记待批准项，由她在回复里请本人在群里说；私聊里排的任务照旧走待批准项。忘掉一个群时，在这个群排的定时任务一起删。
- 办事的命令说明：
  - 没选定的服务第一次写入时，交给模型的是这个服务的整份说明（它列给 agent 的每个入口），不再按工具输出上限截掉中段。
  - Pendo 的 `/日程`、`/待办`、`/日记` 改用清单的 `shortcuts` 声明为 `/pendo event|todo|diary` 的快捷入口：解析到同一个节点，权限、场景和 `effect` 相同，查询不再按删除处理，也不再重复列给 agent；`/help` 在对应条目下标出快捷入口。
  - 提示词去掉“说明要求先查证的，查到结果后再操作”；排定时任务的工具说明写明当前会话里没有可用命令时由她自己到点去办。
- 凭据不留在记录里：清单里声明了 `secret_args` 的命令（`/set_secret` 写的是 2，路径之后到行尾是值）由 agent 执行后，这段凭据在这一轮和这个会话更早的任务记录、执行记录、办事会话里换成“〔已隐去〕”，聊天记录和统一记忆里这个会话已经记下的同样的值一并隐去，配置路径保持可读；哪一处没隐掉会在回复里说。管理员在私聊里用一句话让她改密钥可以一步办成；没人在场时这类命令不执行，也不记成待批准项。
- Pendo：
  - 记账没写分类时，沿用本人同方向、摘要完全相同的账目里用得最多的分类（记成“其他”的不算，次数相同取账目日期最近的一笔）；聊天命令、交互记账和网页新建都按这条规则。新增 `guess:`（`ledger record` 里是 `category_guess`）填写按摘要推测的分类，只在没有历史时采用。`plugin.json` 不再要求记账前先 `/pendo search`。
  - `/pendo settings` 和 `/pendo web` 两个命令组改为 `read`。
  - `/pendo todo done` 的说明写明 ID 的来源和重复执行的结果；交互记账的“0/跳过/默认”按默认规则取分类，网页快速记账的分类占位改为“自动”。
- 其他插件的命令声明：
  - xiaoai 新增 `/米家 查询 <原话>`，只读取设备状态和天气，计划里有设置或动作时整条拒绝；它声明为查询，agent 在同一任务里可以重复执行，定时任务到点时直接执行。`/米家 <原话>` 仍声明为执行。
  - arxiv_filter 的 `/arxiv` 由写入改为查询，定时任务到点时不再等批准；`/arxiv feedback` 仍是写入。
  - minecraft 的 `/mc connect` 不写配置名或写了没有的配置名时，回复里列出可用的配置名（只列名字）。
  - `/reload`、`/kernel`、`/mc`、`/signin` 这几个入口自己只显示状态或帮助，声明由写入改为查询，会改动状态的子命令不变。
  - `/paper` 的说明列出各子命令的参数，不再指向 `/help`；`/闭嘴` 写明不带时长是 10 分钟、最长 24 小时；`/宠物` 写明道具 ID 与名称、私聊里哪些命令要写群号；`/link`、`/unlink` 写明只接受本人直接发送。
- 小青的记忆：
  - 取用时，别主动提的事和办事习惯排在最前，聊天和办事是同一个顺序；说话人一块的字数上限从 700 提到 1200。
  - 群里回话时，除了说话人，还带上这段对话里另外几个人在这个群的简短页面（简介、别主动提的事、稳定的事），按账号认人。
  - 没写进页面的笔记，聊到相关的事时作为相关旧事给出，私聊里取到本人在群里说过的会标明是在群里说的；办事记录不进相关旧事。
  - 没办完的办事任务只在提出后 7 天内写在“和你之间”，过后只留办事记录。
  - 夜间整理看得到每件事的办理结果（结局和执行过的命令），能从发起人的纠正和确认里记下习惯；出处仍只能是他本人的话。群里办事时他说的习惯，回到和他的私聊里也记得。
  - 模型写的页面超出字数上限时删掉最不重要、最久没说起的行，不再整页作废。
  - 提示词里的参考数据段改了说法，让她像自己记得的事那样用；每项上限从 1200 字提到 4000 字，指令隔离不变。
- 小青的生活：
  - 作息每天浮动：〔作息〕条目写了 `±分钟` 的，起床、吃饭、睡觉的钟点每天各偏一点，聊天、主动开口、`xiaoqing_life` 和观测站读到的是当天同一份；她的一天统一从凌晨 5 点算起。
  - 每天的生活小事不再出现固定钟点：模型只选时间段，钟点在段内抽，并避开最近两周用过的。去重范围从前 4 天扩大到留着的 14 天，和旧记录写重的交回去重写一次。
  - 新增“手头的事”：人设卡〔手头〕写起点，进展随每天的小事往下走并存进 `life/pursuits.json`，聊天、主动开口、办事、睡前日记和 `xiaoqing_life` 自己的提示（浏览消化、研究、看视频整理、作品）都带着当前进展。
  - 心境由当天发生的事带出，不再随机抽。
  - 睡前日记写一整天：经 `chat.day` 取当天的线下生活，没上网的日子也有日记；日记上限 300 字，观测站日记页列出当天的小事。当天没轮到或没写成的日记第二天补一次，只补前一天。
  - 周记可以引用当天的日记，修复周日周记常被核对拒收的问题。
  - 旅行明信片手记不再套用同一句式：给出全部画过的地方、最近 8 句手记和最近一篇日记。
  - 群里主动开口要安静多久每天每群浮动（基准的 0.7～1.5 倍），定时检查改为每 5 分钟。每个会话每天的活跃起点比 `active_hours_start` 晚 0～30 分钟，每天第一条不再都落在同一个钟点。
- 群友的说法、黑话和表情：
  - 表达学习存的是群友原话里的短说法（2–16 字，逐字出自原句）和“什么时候这么说”，一批一次审核；每轮挑 3 句给她参考：配了 `embedding` 路由时按和对方这句话的语义相似度排，字面重合再加一点；向量在说法审核通过时算一次并存下，没配路由、1.5 秒内没拿到或请求失败时按字面排。
  - 黑话词条被群友说过几次由代码逐条数，说够 3 次、有两段不重叠用法才推断词义；主动活用只取已确认且记下适用场景的词条。
  - 学习在每条群友新发言记下后触发，她回不回、这一轮归不归办事都一样；通道给的消息时间比本机时钟快时，不再把学习水位清零重学。
  - 表情包候选按当前对话挑，每种情绪一张，写成“名字（情绪；什么时候发）”；网上收集的梗图带着名字和用法导入。
  - 给不给可发素材只看一条：对方要表情，或她最近 6 条发言没带过装饰；三成概率的抽签删除。日志新增 `reply.media`。
  - 人设卡的闲聊示例加了两条配表情的接法。出站标记连候选的括号说明一起抄进来时按括号前的名字对，“想发”后面多打一个字照样认；句尾当文字打出来的内置表情名在所有通道都去掉或换成素材。

## 7.1.0 — 2026-12-16

### 升级须知

- **Pendo 数据库要先离线迁移一次。** 停掉小青，备份 `data/pendo/pendo.db`，运行迁移脚本 `scripts/migrate_pendo_single_timezone.py`，再启动新版本。脚本删掉日程和日程集合各自的 `timezone` 列，把早期写入的、不带偏移的导入导出记录时间换成 UTC。它只在提交 `a72a79fc` 里，用法写在脚本开头，各部署迁移完后就从仓库删掉了。
- **升级前导出的 Pendo Bundle 里，日程和日程集合导不进新版。** 它们带着 `timezone` 字段，导入时按未知字段报错；勾选“跳过校验错误的记录”时只导入其他类型。要留作备份的，升级后用新版重新导出一份。
- **公开站点的端口只从配置读。** `plugin.json` 的 `web` 用 `"public": true` 声明公开站点，不再写 `port`。端口写在 `plugins.<插件>.web_port`，示例配置按登录站点的 `web.port` 往后排，观测站是 `12002`。没写端口时这个站点不启动，并记一条 `web.port_missing` 错误日志。
- **手机上的 Scriptable 小组件脚本要换成这一版**，接口字段的变化见下面的“网页代码清理”。
- **`plugin_execution.overrides` 收紧。** 键必须是插件名（小写 ASCII 标识符），值里不能再写 `drain_timeout_seconds`：停机时所有插件共用顶层的排空期限，写在 `overrides` 里的值从来没有生效。这样写的配置现在校验不通过，小青启动不了。
- **OneBot 通道只认 `inbound_trusted_tls_proxy`。** 在 OneBot 通道里写 `trusted_tls_proxy` 时配置校验不通过（原来写了也不生效）。Telegram 和 Generic 仍用 `trusted_tls_proxy`。
- **群里认名字跟着 `bot_name` 走。** `bot_name` 没写或写成空字符串时，群里叫“小青”算在跟她说话，首尾的空白也会去掉；原来不写 `bot_name` 时，群里叫名字不算。
- **用自己人设卡的部署**：随仓库发布的 `plugins/xiaoqing_chat/config/xiaoqing_config.json` 不再带身份追问和索要提示词两条 regex 规则，这两种情况由人设卡处理。自定义的人设卡要写上这两种情况，或在部署配置里加回规则。人设卡里“被抓包会认”“缺内容时请对方提醒”两句也改成了描述反应，可以照着改。
- **插件作者**：
  - `plugin.json` 不再接受 `schema_version` 字段，写了的插件加载失败。
  - `PluginContext.channel_id` 改名为 `current_channel_id`；`PluginContext.services` 删除，统一用 `context.capabilities.services`。`services` 和 `person_services` 只列出提供方已加载的服务，`.get()` 返回 `None`，`[]` 抛 `KeyError`。
  - 取当前时间只用 `context.now()`，新增 `context.timezone()`；`core.shared.constants.now_in_configured_timezone` 删除。
  - 新增 `core.sdk.ai.route_configured(context, route_name)` 和 `core.sdk.router.subcommand_name(node, word)`。
  - 删除 `core.runtime.plugin_execution.invoke_loaded_plugin` 和 `core.shared.atomic_store.write_private_json()`（改用 `protect_directory()` 加 `write_json()`）；`CommandSpec.from_manifest` 的 `execution_gate` 必填；router 的上下文辅助函数、`offer_material`、`retract_material`、`send_sensitive_private`、`default_group_targets` 不再接受缺字段的上下文替身。
- **安装**：删除空的 `web` extra，`all` 里也去掉了。`astro` extra 加上 `requests`。
- **回滚到 7.0.0 前**，先删掉 chime 和 earthquake 的投递进度文件：新版写出的进度文件不带 `version`，7.0.0 的代码不认。

### 变化

- Pendo 的统计页重新排成图表瀑布流。上面是读数、关键洞察和全年活动日历，下面按模块排开：
  - 收支：走势、支出分类、收入来源、单笔金额、星期分布和近 6 个月的同比环比；
  - 待办：结果、新增与收口、优先级、计划和分类；
  - 日程：密度、常见时段、周内时段热力图和分类；
  - 笔记：节奏、分类和高频标签；
  - 日记：字数、心情走势、心情分布和模板。
- 统计页通过按钮切换时段。没有数据的模块只占一行。
- 统计页的数据由新接口 `/api/stats/overview` 一次返回，`/api/stats/ledger`、`/api/stats/tasks` 和 `/api/stats/events` 移除。
- 所有图表悬停时显示数值。总览页的支出走势和统计页用同一种画法。
- 多节点日程的详情列出全部节点，标出当前这一个，其他节点可以直接点开。重复日程的详情列出这一次之后的 12 次。整体的详情、编辑和删除按“多节点日程”或“重复日程”称呼。
- “小青”页和 Pendo 的页面用同一套页头、面板、卡片、开关和空状态。嵌在 Pendo 里时左边和上边与其他页面对齐，滚动条贴着窗口右边。
- 这套样式由 Core 的 `shared/theme.css` 提供：页面骨架、页头、面板、卡片、读数卡、标签、分段按钮、空状态和开关。
- 各页的页头统一由同一个函数生成。统计页和数据迁移页补上了眉题，总览页和记账页的标题与侧栏一致。
- 观测站的子页面用同一种页头（眉题、标题、一句说明，右边放链接或日期），左边和导航栏对齐；足迹、旅行、指南和日记正文限制行宽，研究手帐分成“查到的事”和“课题进度”两栏。日记、指南和统计里的切换按钮选中时都是金底。
- 观测站的生活统计重新设计：读数卡、七日活动表（六类上网活动、研究和查词逐天列出）、每天新增和想分享的经历、想分享经历的钟点分布、最近半年的记录日历，以及各本手帐的条数和课题状态。悬停或聚焦时显示数值。
- 统计页的“新增经历”改为只数经历，不再算上查小课题时读到的资料，和足迹、`/life stats` 的 `experience` 一致。研究日没记下轮次和要点时，读数卡写“几天没记下要点”，表格里写 `?`。
- Pendo 导入完成后，“失败”一栏列出出错的文件、行号和原因。操作记录里的导入写“新增 N，跳过 M”。
- Scriptable 小组件同步日历时只按 `Pendo-ID` 认领事件。只带同步标记、没有 ID 的事件当作用户事件，不再改写或删除；“清理日历”仍会删掉它们。
- 网页代码清理：Pendo、“小青”页和观测站去掉了没人读的接口字段和参数、重复的校验和兜底、只转发的包装和没用到的样式。接口上的变化：
  - Pendo 去掉 `summary_only` 参数；增删改的返回不再带 `display_id`、`child_display_ids`，搜索不再带 `page`、`page_size`，日程详情不再带 `event_role`、`event_collection_kind`，同组日程由 `related_instances` 改为 `series`，每项多了 `id` 和标出当前这一次的 `current`。
  - Pendo 统计不再带 `range.granularity` 和待办优先级行里的 `priority`；导入预检不再带 `files`、`bundle_id`、`counts.total_samples`；总览的本月支出只在 `month_summary` 里，最近账目和已完成待办只取页面显示的 5 条和 4 条，日记概览的最近条目是 4 条。
  - Pendo 的 `/items` 和搜索结果不再带 `timezone`、`end_time`、`reminder_rules`、`event_role`、`event_collection_kind`（日程页读自己的 `/events/*` 接口）。导出预览不再带 `total` 和 `selection.preset`，操作记录去掉 `offset` 参数。导入选项头 `X-Transfer-Options` 写错时统一返回 422 “Invalid import options”，`types` 为 `null` 表示全部类型。
  - 小组件的摘要和日历条目只带小组件读的字段，`links` 只剩 `dashboard` 和 `events`；摘要去掉只给测试用的 `now` 参数。
  - 观测站的 `api/archive` 不再带 `today`，每条经历多一个按凌晨 5 点换日算好的 `day`，`week[].episodes` 改名为 `week[].experiences`；旅行明信片的 `src` 是相对站点的地址。
- Pendo 的笔记页和日记页共用同一套摘要卡、双栏布局和面板头部、主体样式。笔记页的面板说明行距与日记页一致，窄屏下也和日记页一样收紧摘要卡和面板内边距；日记页窄屏下当天日记的内边距同样收紧。
- Pendo 只用用户设置里的时区，默认 `Asia/Shanghai`，可以在 `/pendo settings` 或网页的设置页修改。日程和日程集合不再各存一个时区，输入的时间、显示、“今天”和日期范围、重复日程、提醒、简报、统计、Widget 和导出都按这一个时区计算。改了时区后，已有记录的时刻不变，按新时区显示；原来单独设了其他时区的日程也按用户时区显示。导入的账目没写日期时按无效记录处理。
- Pendo 网页和接口之间的时间只有一种写法：接口返回的时间戳都是用户时区、带偏移的 ISO 字符串，例如 `2026-12-15T14:00:00+08:00`；网页发来的新时间是不带偏移的墙钟时间，按用户时区读。网页不再自己换算时区。接口上，日程和集合的请求体去掉 `timezone`，导出请求去掉 `selection.timezone`，总览的日程去掉 `start_epoch_ms` 和 `end_epoch_ms`。
- Pendo 演示空间不再限制同一个来源 IP 每小时的创建次数，仍是同时最多保留 20 份。
- 小青的记忆：
  - 问句、试探里带出的说法（“我上次跟你说过……你还记得吗”）不再当成对方告诉她的事记下。
  - 朋友在聊天里说起的考试、面试、出行这类有日子的事，夜间整理会记进他的页面（以前被当成 Pendo 的一次性日程跳过了）。日子还没到的事，在聊天、主动开口和替他办事时都会带日期给她；他在群里说的，在和他的私聊里也能看到，并注明是在群里说的。他改了时间，原来那条跟着改，不再留下两条；日子没到时聊到这件事不算问过。
  - 修复：聊天侧一直对不上已有的话头（抽取用原始账号比对，记忆里存的是主账号标识），对方说了结果或她已经问过，都没有被记下。
  - 对方说“当我没说过”“别再提了”后，这件事在整理时标为“别主动提”，之后换说法也不会放松；这句话也不再变成办事记录或她的承诺。
  - 她的承诺只记聊完以后还要去办、办完能交代的事；陪着聊的客套话、答应保密不再记成承诺，“记不清、不知道”不再记成她的近况。
  - 自我页“最近三周”按说的时间算；自我页和网上生活说到同一件查明白的事时，不再一详一略说两遍。
  - 修复：绑定账号合并私聊记忆时，原话已过保留期的笔记不再指到主账号私聊里的另一条消息。在没有页面的范围里 `/mem forget` 不再生成空的页面文件。
  - 记忆插件不再接受聊天写入 `person.pref`（这个写入路径早已没有调用方）。
- 小青的聊天：
  - 群里没人叫她的消息，她可以自己决定接不接；只有她刚回过的那个人紧接着说的话，才算在接她的话。她说要潜水、或被说插话太多之后会安静下来，插话也少了空话。插话概率配置没变。
  - 叫着名字道过晚安后，对方再回一句晚安，她不再接话。
  - 群里主动开口说轻松的事时，也会顺手配一张表情包。
  - 聊天里能说起她还没查完的小课题和查到的内容。每天的生活小事里有午饭和晚饭吃了什么；小事、细节、近况、往事的长度上限和提示一致（30、50、30、50 字）。
  - 提示词去重：同一要求只说一处，用真实模型对比改前改后，没有退化。
  - 修复：后台精修表情后梗背景不再丢失；本会话没有黑话时 `/xc jargon` 说“还没有学到”，不再列出“共 0 条”；句尾垃圾词过滤多认一个词；`/channel groups` 的帮助文字改为“群范围键”。
- 小青办事（agent）：
  - 要花一会儿的事，她动手时先说一句在做什么，当轮等不到结果时先发这句，结果办完再发；同一个人的上一件还没办完时，她用自己的话说明。
  - 办不了的事（跑代码、替你私信别人等）她直接说做不到，不再提“权限”“Bot 管理员”。
  - 只为真正办了事（执行过命令或工具）的一轮留办事记录；问“你能做什么”、只查了命令说明的一轮不再留记录，也不会以“受阻”挂在人物页上。定时任务到点时交给插件核对的原话，只有排这件事那一轮说的话。
  - 修复：`/agent stop` 被拒时命令结局记为失败；任务刚在当轮等待到点时结束、还在写记录时，当轮不再把结局交给聊天，结果照常单独发出。
  - 没装 agent 时，“小青”页的批准和删除定时任务返回 503（原来 500），聊天不再每轮先请 agent 判断再记警告，agent 也不再向模型列出没装插件对应的工具。
- Pendo：
  - 日记提醒、每日简报和财务总结只补发停机或卡顿时错过的那一次；设定时间在上次检查时就已经过了的，当天不再马上补发（例如 21:30 以后才开始用 Pendo）。
  - 网页修复：日程时间线选“自定义”时不再报“加载日程失败”；日记的记录时间可以写成“YYYY-MM-DD HH:mm”；导出预检的警告超过 100 条时按实际条数显示；`/api/items` 的日期筛选按用户时区比较，一端带偏移时不再返回 500；网页设置只接受三个开关，其他键（包括演示空间自己用的）不能从网页写入。
  - 导出用和其他地方相同的严格范围解析；删除整个多节点日程时提示可以撤销；撤销集合编辑时写出集合名；规则解析出的待办类句子保留说出的时间；清理后标题为空时拒绝；删除时先拿写锁再检查条目还在。
  - 日记页的连续天数只按用户时区的“今天”算，`/api/stats/diary/overview` 不再接受 `today` 参数。
- 其他插件：
  - 子命令的写法和别名只写在各插件的 `plugin.json`，`/help` 里都能看到。随之的可见变化：`/ssh 列表 x` 这类精确子命令后多了文字时回复该子命令的用法；青宠和小爱的英文子命令不分大小写；`/flickr interesting` 回复“未知 Flickr 命令”；`/help` 翻页参数写错时提示页码要求；`/dict`、`/github`、`/earthquake`、`/猜数字`、`/alpha`、`/kernel`、`/color star` 参数里的制表符和换行按空白处理。
  - 青宠：私聊 `/宠物 状态` 遵守所选群的开关和封禁；不带群号时跳过停用的群和本人被封禁的群。
  - Minecraft 删除和子命令重复的 `/mcconnect`（`/mc连接`）、`/mcdisconnect`（`/mc断开`），改用 `/mc connect`、`/mc disconnect`（`/mc 连接`、`/mc 断开`）。
  - codex 删除设置 `emergency_queue_limit`（它从不先于每会话上限触发，部署配置里留着会被忽略）。
  - arxiv_filter 的设置只从 `plugins/arxiv_filter/config.json` 读，缺键直接报错；`update_status.json` 不再写 `last_sent_time`。
  - `/paper summarize` 没给 `summary` route 配模型时显示摘要原文和启用提示；Europe PMC 返回结构异常时这篇论文按没有摘要处理，不再让整个查询失败。
  - Jupyter 内核启动的就绪和 matplotlib 初始化共用 60 秒期限，机器繁忙时首次启动不再失败。
  - 修复：QingSSH 每分钟的孤儿连接清理调用了已删除的方法，有 SSH 连接时一直报错、孤儿连接断不掉。
  - `config/secrets.json.example` 列出 A 岛订阅种子 `plugins.adnmb.uuid`。
- Core：
  - 修复：命令或网址入口回空消息时，投递回执按“没发出”结算（原来一直不结算）；HTTP 动作模式下的发送回执回调在消息所在的通道里运行，发 QQ 表情后不再记 `media.bookkeeping.failed`。
  - 日志：事件名统一成 `<领域>.<动作>`（shell、jupyter、minecraft、qingssh 等）；shell、jupyter、minecraft、qingssh 改记 `command_chars`、`code_chars`、`response_chars`，不再有永远是 `<redacted>` 的字段；原来被屏蔽的计数和原因字段改成能显示的名字；Telegram 改用结构化事件，不再记录 update_id 和 offset。
  - 开发依赖和 CI 的 `build` 固定为 1.6.1（1.5.1 已被 PyPI 撤回）。
- 全项目按 clean-code 清理：删掉走不到的分支、没人读的字段和参数、只为测试存在的接缝和重复实现；测试只测行为，替换边界而不 patch 产品内部。

## 7.0.0 — 2026-12-15

### 升级须知

- **已有实例要先离线升级。** 账号统一写成 `channel_id:peer_id`，会话范围使用可逆的新格式，平台连接设置移到 `channels.<channel_id>`。7.0.0 只读这种新格式。离线升级脚本 `scripts/migrate_addresses.py` 只在提交 `e76629f0` 里，用法写在脚本开头，实例升级完后它就从仓库删掉了。脚本同时把 6.0.0 的 Pendo、QingPet、ADS、QingSSH 和小爱数据改成现在的写法，各插件运行时只认新写法。Pendo 网页演示空间不保留。升级后重新签发 Pendo Widget 令牌，并用 `/adnmb feed add` 重新添加 A 岛订阅。
- **投递上限的配置项改名**：`plugins.qingssh` 的 `qq_max_actions`、`qq_max_text_chars`、`qq_max_message_chars`、`qq_head_chars`、`qq_tail_chars`、`qq_send_interval_seconds`、`qq_send_timeout_seconds` 改用 `delivery_` 前缀；`plugins.codex` 的 `max_qq_text_chars`、`max_qq_images` 改为 `max_delivery_text_chars`、`max_delivery_images`。升级脚本会改好 `config.json`。
- **Chat 移除三项默认关闭的功能**：本地知识库、表达复盘和私聊深度对话，连同 `/xc brain` 命令。配置里的 `knowledge`、`reflection`、`brain_chat`、`memory.min_score`、`active_topic_reply_probability` 和 `media.emoji_auto_collect_requires_approval` 不再读取，可以删掉。自定义人设卡里有〔深度对话〕标记的小节要先删掉或换成〔聊天〕，否则人设卡加载失败。表情库里 `pending`、`rejected` 子目录的图片也会被使用，不想用的先删掉。
- **`/qq` 改名为 `/channel`，会话范围改用完整范围键。** `/channel`、`/companion` 和 `/mem` 不再接受 `u<QQ号>`、`g<群号>`。群的范围键用 `/channel groups` 查，私聊的范围键按[地址格式](docs/06-configuration.md#地址格式)生成。
- **Codex 设置写错时插件加载失败**，日志写明是哪个字段，不再悄悄换成默认值。
- **Smalltalk 只喊名字的短句只读 `小青.json`**，`responses.json` 不再使用，要保留的内容移到 `小青.json` 的 `小青` 数组。
- **其他闲聊插件没有回复时不再转给 Smalltalk。**
- **不用的通道地址要删掉整个字段**，`onebot_http_base`、`onebot_ws_uri` 写成空字符串会被拒绝。不主动连接 WebSocket 时写 `"enable_ws_client": false`。
- **插件目录名以 `_deprecated` 结尾时不再自动跳过**，停用插件请在 `plugin.json` 写 `"enabled": false`。
- **自己写的插件要改导入路径**：插件接口在 `core.sdk`，通用工具在 `core.shared`，运行时和通道实现分别在 `core.runtime` 和 `core.channels`。账号参数是带通道名的字符串。`context.platform`、事件里的 `platform_extra` 和 `metrics.get_summary()` 已移除，指标改用 `context.metrics.summary_snapshot()`。
- **自定义 Bridge 上报事件时只接受文档列出的字段**，多余字段返回 HTTP 400 或关闭 WebSocket。
- **状态文件不再另存 `.bak` 副本，也不再从副本恢复。** 写入仍是一次完整替换。文件读不懂时报错并保留原文件，不会从空数据开始。升级脚本会删掉旧副本，以及已停用功能留下的聊天资料、检查点和隔离文件。
- **自己写的插件还要改这些接口**：
  - `load_json(path, default)` 必须给默认值，内容损坏时抛 `ValueError`。`AtomicJsonStore` 和 `quarantine_corrupt_file()` 已移除，统一用 `load_json()`、`write_json()`。
  - `DeliveryReceipt` 去掉 `expected_actions`、`committed`、`outcome` 和 `callback_error`，只看 `resolved` 和三个回调。
  - `AICompletionResult` 只有 `response`、`profile`、`finish_reason` 和 `content`。`transcribe()` 只收 MP3，去掉 `audio_format`。
  - 插件的网页改在 `plugin.json` 的 `web` 里声明，由 Core 监听端口和处理登录。`web_person` 能力已移除，改用 `core.sdk.web.web_visitor()`。
  - `context.has_session()`、`context.is_group_muted()` 和 `core.sdk.plugin_base.Event` 已移除。
  - 服务的载荷一律是字典，`voice.synthesize_text` 和 `chat.reply` 改收 `{"text": 文字}`。调用方和发起人改从 `context.caller`、`context.principal` 读取，载荷里不再有 `caller`、`principal_kind`、`principal_scope` 和 `chat`。
- **网页由 Core 统一提供，监听设置移到顶层 `web`**：`plugins.pendo` 的 `web_enabled`、`web_host`、`web_port`、`web_session_cookie_secure` 改为 `web.enabled`、`web.host`、`web.port`、`web.secure_cookie`，升级脚本会改好。`web.enabled` 和 `web.host` 同时管小青观测站，观测站的端口仍是 `plugins.xiaoqing_life.web_port`。`web.host` 不是本机地址又没开 `secure_cookie` 时，小青不会启动。升级后网页要重新登录一次，网址不变。
- **`/pendo web start` 和 `/pendo web stop` 移除**，网页随小青启动和停止。不想开网页时把 `web.enabled` 设为 `false`。
- **升级后第一次打开 Pendo 网页要强制刷新一次（Ctrl+F5）**，否则浏览器可能混用旧脚本，页面显示“加载失败”。以后更新不再需要，Pendo 网页和观测站的文件每次都先核对再用缓存。
- **`websockets` 要 14.0 或更新的版本。**
- **聊天的 `life.open_loop_followup_hours` 最大是 168 小时**，写得更大时聊天配置加载失败。统一记忆里的话头在约定时间后 7 天就结束，更大的值没有作用。
- **监控脚本 `run-bot-monitor.ps1` 只剩 `-NapCatPath`、`-DisableNapCat` 和 `-Stop` 三个参数**，日志大小、份数和检查间隔使用固定值。

### 通道与账号

- **同一个实例可以同时接多个通道**：QQ（OneBot）、Telegram 和自定义 Bridge，各自配置凭据、默认群和监听端口。事件按通道去重，Telegram 在队列满时保留更新并稍后重试，启动时连不上就在后台重连，其他通道照常工作。
- **`/link` 把不同通道的账号绑到一个主账号**：签发认领码的一方是主账号。绑定后共用记忆、日程、任务和权限，回复发回提问的通道，定时推送和主动私聊发往主账号。副账号已有的数据先列出条数，确认后合并。非管理员的主账号不能绑定管理员账号。
- **`/unlink` 双方都能解除绑定**：副账号直接发送，主账号用 `/unlink <账号>`。解绑后，副账号登录网页时生成的 Pendo 日历订阅不再显示主账号的日程。
- **`/link primary` 把已绑定的另一端换成主账号**，不用先解绑。数据、定时任务和提醒跟着搬过去，以后的主动消息发到新主账号。已登录的网页、Pendo 小组件令牌和日历订阅照常可用。
- 绑定的账号里有任意一个是 Bot 管理员，各端就都有管理权限，和谁是主账号无关。解绑后只有写在 `admin_user_ids` 里的那一端保留。
- `plugins.xiaoqing_companion.default_on` 里写副账号的私聊范围时，算主账号那一本账。
- 绑定时，副账号的 Codex 会话交给主账号继续使用。主账号已有同名会话时，副账号的会话归档到主账号名下。Chat 收藏的表情按来源会话合并。
- 管理员私聊用 `/channel` 管理当前通道，`groups`、`members`、`look`、`say`、`recall` 和 `call` 的参数见 [XiaoQing Chat README](plugins/xiaoqing_chat/README.md#channel查看和操作当前通道)。
- 插件在 `uses_services` 里申请其他插件的服务，用 `CommandOutcome` 返回写入状态和记录编号。
- 一项服务能给谁用、要以什么身份用，写在提供方自己的 `plugin.json` 里。新增服务或换一个插件提供同名服务，不用再改 Core。

### 变化

- `ai.chains` 可以给一组主备模型起名，多个插件共用。`ai.models` 里模型名与上游一致时只需填写 `provider`。
- 所有通道共用一个入站队列，容量由顶层的 `inbound_workers` 和 `inbound_queue_size` 决定，默认仍是 8 和 200。
- 小青代办时，写入类命令没有返回执行状态就先核对结果，不再往下执行。执行记录随任务记录和办事会话保留，不再固定留 200 份。
- 长消息拆成几条发送时，第一条就被拒绝则不再发后面几条。
- OneBot 消息按 `message_type` 区分私聊和群聊。私聊报文附带群号时，回复发给本人。
- 推送目标写了没有配置的通道时，日志记 `send.channel_missing`。
- Pendo 和 QingPet 的数据库改用磁盘回滚日志，绑定账号时可以和身份库一起提交。
- Pendo 移除没有页面使用的网页接口：`/config/categories`、`/config/diary/moods` 和 `/events/categories`。登录和退出改用 Core 的 `/session`，演示空间改用 `/api/demo`，原来的 `/api/auth/` 不再提供。其余接口不再返回网页和小组件都不读的字段。
- Pendo 每次都直接读数据库，不再有最长 30 秒的旧数据。已确认的提醒历史改在每天 00:15 清理。
- Pendo 的导入导出包去掉 SHA-256 和条数核对，清单不再列出文件。以前导出的备份照常能导入。自己生成的包要写 `bundle_id`，缺少时导入会被拒绝。
- Pendo 的聊天命令和网页用同一套规则新建、修改和删除条目：
  - 聊天里改日程的开始时间，结束时间跟着移动，不再留在原处。
  - 完成、取消、重新打开待办，以及修改或删除提醒，都可以用 `/pendo undo` 撤销。
  - 网页写日记没选心情时，按正文判断心情和分数。分类统一记为“日记”。
  - 网页写笔记可以不填标题，从正文取标题。日程和笔记没写分类时，都用设置里的默认分类。
- “小青”页从 Pendo 网页搬到 `/xiaoqing/`，归 `xiaoqing_companion`，没装 Pendo 也能用。新增 `/companion web` 私聊领取登录码，同一次登录两边通用。Pendo 侧栏的工作区里仍有“小青”，和日记一样在 Pendo 的内容区里打开。页面上的时间按小青所在的时区显示。
- `/companion status` 不再显示页面编号和笔记编号。
- Codex 的会话索引损坏时插件报错并保留原文件，不再从空列表开始。
- Codex 会话的工作目录不在 `allowed_cwd_roots` 时，会话保留，执行任务时才拒绝。
- ADS Paper 的数据文件损坏时保留原文件并停止读写，等待人工修复。
- 天文词典在首次查询时读取一次，换文件后需要重启。
- Pendo 笔记页的趋势图在 7 天以内按日、62 天以内按周、更长按月分段。概览页的日期参数只接受 `YYYY-MM-DD`。日程节点与所属集合同名时，小组件和日历订阅只显示一次标题。
- QingPet 移除从未触发过的“已死亡”状态。
- QingPet 不再另记资产账本，`/宠物 管理 统计` 不再显示“金币账本”一行。升级脚本会删掉对应的两张表，金币和友情点余额不变。
- QingPet 管理员重置宠物时，冷却和当天次数一起清掉。
- QingPet 的留言、操作日志和展示会截止时间显示上海时间。
- `/set_secret` 拒绝写在未配置通道上的管理员账号，避免写错通道名后管理员全部失权。
- QingSSH 连接没有登记过指纹的主机时，说明是 `known_hosts` 里没有记录。
- `/life methods` 不再显示使用次数，`/life` 不再生成“最近常看……”快照。
- 自定义颜色只按条数限制，每个群或用户 200 条。
- OneBot 消息里的 `message` 要是数组或 CQ 文本，写成 JSON 字符串的数组按普通文本处理。`onebot_token` 不是字符串时启动失败并说明原因。
- `config.json` 不是合法 JSON 时，日志给出出错的行号和列号。
- 入站队列满和处理失败的日志改名为 `inbound.queue.full` 和 `inbound.handler.failed`。
- 移除压力测试脚本 `scripts/run_core_pressure.py`。
- Pillow 归入基础依赖。只装基础依赖时，小青也能启动。
- 日志显示布尔值、返回码、概率、各类计数、原因统计、各步用时和中文命令名，账号、正文和密钥仍写成 `<redacted>`。
- `config.json` 没有 `plugins` 段时，公开网页使用清单里的端口。`session_timeout` 小于 0.001 时，配置校验直接报错并指出字段。
- Windows 上找不到外部命令时，`/shell` 提示“找不到可执行命令”，和 Linux 一致。
- CDS 主站不可用时，`/astro obj` 改查 SIMBAD 的哈佛镜像。
- `/pendo event reminder` 和 `reminders` 作用相同。`/pendo import` 的说明按实际的导入规则改写。
- QingPet 的小球可以用 `/宠物 使用 小球` 给宠物加心情。移除从未生效的喜好食物加成。
- `/life methods` 会继续积累：每次研究记下查法和有没有查到，睡前整理据此提炼。`activity_affinity` 不再读取 `anime`。
- 查明白的事最多可以在统一记忆里保留 730 天，和 `learning_keep_days` 的范围一致。
- 聊天关闭 `humanize.enable_typing_delay` 后，气泡之间不再停顿。
- 准备 arXiv 训练数据前必须设置 `APOD_ROOT`。

## 6.0.0 — 2026-12-05

### 升级须知与数据检查

- **检查 `config/config.json` 中的 `plugin_execution` 字段**：本版本移除了熔断与独立同步队列限额字段（`failure_threshold`、`cooldown_seconds`、`sync_parallel_limit`、`sync_queue_limit`）。若旧部署配置在 `plugin_execution` 或其 `overrides` 中填写了这些字段，升级前请先删除，否则启动校验会拒绝加载配置。
- `data_root` 的相对路径从运行目录（`--root`）解析。使用 wheel 或指定了其他运行目录的部署，请先停服、确认旧数据位置并备份。wheel 的旧数据可能位于安装环境的 `site-packages/data/`，源码安装的旧数据可能位于源码目录。升级前保留旧环境，核对新位置已有的内容。继续使用原目录时请填写绝对路径，每份数据目录只交给一个进程使用。
- `/xc 重置` 会永久删除所属会话的现行数据、旧人物资料与话题摘要、回想与规划记录、事实抽取进度、未完话头及相应备份。升级时已有的 `forget_pending.json` 记录会在启动后按此范围重试。需要保留的资料应在启动前备份。
- 共用的自我陈述和导入标记按来源会话清除。`plan_reply_log/` 按文件名归属整份删除，同一文件内混写的内容随之清除。生活插件同时取消该会话的看视频任务，清理任务记录和备份。`state.json.corrupt` 可能包含多个会话的身份信息，须由管理员单独核对。

### 插件契约与结构变更

- **统一插件入口与出口**：命令、会话和消息监听回调统一使用 `async def handle(request: PluginRequest, context) -> Segments`；生命周期钩子统一使用 `async def init(context) -> None` 和 `async def shutdown(context) -> None`；定时回调统一使用 `async def <handler>(context) -> list[ScheduledDelivery]`。自定义插件的管理员命令在清单中填写 `"permission": "bot_admin"`。参见[插件开发指南](docs/03-plugin-development.md)。
- **插件完全独立与资源归位**：默认人设卡位于 `core/persona.md`，Agent 执行提示位于 `plugins/xiaoqing_agent/agent.md`。Chat、Agent 和 Life 通过部署配置顶层 `persona_file` 共用自定义人设卡，相对路径从部署的 `config/` 目录算起。Chat 专用的 `personality.persona_file` 优先，相对路径从聊天插件的 `config/` 目录算起。安装目录内定制过资源的部署，应在升级前备份定制文件。

### 运行行为与新增内容

- **架构瘦身与简化运行模型**：移除进程内插件热重载、源码监听、配置双源热更、在线令牌轮换和熔断调度；手动编辑配置、密钥或插件源码后，重启服务加载变更。插件通过 Core 写入密钥时，成功提交后更新当前进程使用的凭据。
- 入站 HTTP 和 WebSocket 共用有界队列，同一会话按顺序处理。队列满时，HTTP 返回 503。
- 聊天回复在内容为空或缺少必要依据时最多修正一次，移除已退役的 `/xc review` 子命令；生活插件从有来源的材料形成研究记录，并从当前活动和近期经历整理对话上下文。
- Pendo 导入先预览并检出同包重复来源 ID，再用一个事务写入。支持跨批次导入保留记录关联（逆序缺失依赖时返回可重试的 422 提示），已存在的记录 ID 会跳过并在结果面板有限展示明细与准确总数。导出保留金额和记录之间的关联。
- 发布角色设定图册、Live2D 模型（含夏日款）及可嵌入 Web/桌面宠物资源，并更新文档架构图。
- 部署前可分别验证私聊和群聊命令、入站过载恢复，并对独立测试账号的聊天样例进行评阅。
- Codex 会话从归档时开始计算 `artifact_retention_days`，默认保留 30 天。升级前已有的归档沿用原目录时间。
- Smalltalk 问答库优先从 `.bak` 恢复缺失或损坏的主文件。两份均不可读时，管理命令保留文件并报告故障，普通闲聊交由 Chat 处理。管理操作记录 `QA_audit.json` 使用相同的备份恢复规则。手动清空问答库时需同时删除主文件及其备份。Pendo Widget Token 填写在 Scriptable 脚本顶部的 `TOKEN`。
- 进程收到关停请求后等待资源清理结束。期间取消调用方会在清理完成后传播。

## 5.6.0 — 2026-11-30

### 升级须知

- **升级前备份。** 停止 XiaoQing，备份现有数据目录。使用项目同步脚本时，先运行 `scripts/sync_to_remote.sh --dry-run` 核对任务推送目标和待删除文件。

- **安全修复：`/mc "run" …` 和 `/mc -- run …` 让普通成员执行了只给 Bot 管理员的 `run`、`connect`、`disconnect`**（5.5.0 就有）。现在 `/mc` 只按 Core 解析到的子命令执行，这两种写法回复“没有这个用法”。升级前不能确认的部署，先停用 `minecraft` 插件。

- **A 岛订阅命令改了**：`/adnmb` 的 `-d/--feed`、`-a/--addfeed`、`-e/--delfeed` 删除，现在是未知选项。订阅改用 `/adnmb feed list|add|del`（中文 `/adnmb 订阅 列表|添加|删除`）。

- **私聊领宠物任务奖励的写法改了**：`/宠物 任务 <群号> 领取` 只回用法，不再领奖励。改用 `/宠物 任务 领取 [群号]`，群号写在子命令之后。

- **私聊主动联系改为只找账本开着的人**：`proactive.private_user_ids`、`private_max_per_day`、`private_min_interval_hours` 删除，写在配置里也不再生效。账本默认全关，示例配置里的 `plugins.xiaoqing_companion.default_on` 也是空的 `[]`，照抄示例或什么都不配时私聊不会主动联系任何人；要开就在 `default_on` 里列出 `u<QQ号>`，或者本人私聊发 `/companion on`。次数和间隔改用 `proactive.private_daily_budget`（默认 6，私聊里看完视频的回话也算在内）和 `proactive.private_min_interval_minutes`（默认 90）。

- **arXiv 论文只递进三类范围的账本**：这次推送的会话、列在 `plugins.arxiv_filter.offer_scopes` 里的范围（示例配置里是空的 `[]`）、给过论文反馈（`/arxiv feedback`）的范围；账本默认关，没开的不收。没有推送群的部署（只用私聊）在后两类范围至少有一个时，定时检查照常筛选、只递素材，不推送列表、不提交 Codex 摘要；一个也没有时定时检查直接跳过。

- **新的定时任务 `xiaoqing_chat.urgent_proactive`（每分钟，`targeted`）要配目标群**：它是账本收下高优或快到期素材后的高优检查，目标群按它自己的 id 解析，读 `plugins.xiaoqing_chat.schedules."xiaoqing_chat.urgent_proactive".group_ids`，没写时用 `default_group_ids`。部署配置里给 `xiaoqing_chat.proactive` 单独写了 `group_ids` 的，给它写同一份。同步前的 `--dry-run` 会把它列为新增的一项，核对它的群和 `xiaoqing_chat.proactive` 相同后再加 `--accept-target-changes`。

- **`github`、`apod`、`twitter` 可以往账本里递素材，默认不递**：`plugins.github.offer_scopes`、`plugins.apod.offer_scopes`、`plugins.twitter.offer_scopes` 默认都是 `[]`，写进 `u<QQ号>` / `g<群号>` 才递；`github` 的新定时任务 `github_offers` 在没写范围时不抓取。

- **每日模型预算**：`plugins.xiaoqing_life.max_llm_calls_per_day` 默认从 30 提高到 60，配置里自己写了的照旧；朋友请她看的视频另有 `max_watch_llm_calls_per_day`（默认 65）。

- **`/xc 重置` 清得更多**：除了聊天自己的数据，还删除各插件为这个会话记下的数据，包括 agent 的任务记录、执行记录、办事会话、工作目录（私聊还有待批准项和免问清单）和 agent 在这个会话用的 Codex 会话。群里的确认提示已写明这一点。

- 私聊中形成的自我记录归属于该私聊。旧部署如果保留了全局私聊记录，启用统一记忆前请核对这些记录的归属，以及其他记忆页对它们的引用。

- **统一记忆的页面会在夜里各重写一次**：人物页和群页多了“在做的事”一节，提示词版本加一，已有页面按 `max_page_rewrites` 的预算逐份重写。

- **网上生活里写过 `seed_interests`、`blocked_keywords`、`session_minutes`、`activity_affinity` 的部署，升级后这几项开始生效**：Core 交给插件的列表是元组，原来的读取只认列表，这四项一直在用默认值。没写 `seed_interests` 时默认从 13 个变为 21 个，和人设卡的喜好对齐。

- **看视频要有 `ffmpeg` 和 `ffprobe`，没有字幕的片段要转写路由**：两个程序缺失时她只读字幕和文字；`plugins.xiaoqing_life.ai.routes.transcription`（OpenAI 兼容 `/audio/transcriptions`）没配时不转写。朋友发视频给她看（`life.enable_watch_requests`）默认开着，网上生活的 `enabled` 关着时不登记。

- **自己写的插件最好给命令声明 `effect`**：不写也照常加载；`effect` 现在有五个值，没写性质的命令在没人在场的定时任务里一律不执行、先问发起人，也不能免问；带子命令的命令组只算自己写的那一条，没写就是没有声明。写法见 `docs/03-plugin-development.md`。

### 变化

- **Pendo 日历订阅。** 在 Pendo Web 设置中生成、轮换或撤销私有 `.ics` 链接，系统日历可订阅该账号保留的历史和未来日程。Scriptable 小组件默认只显示内容，`clean-calendar` 命令可预览并清理旧日历副本。[iPhone 设置指南](docs/pendo-scriptable-widget.md)

- **主动开口与账本**（Core、`xiaoqing_companion`、`xiaoqing_chat`、`arxiv_filter`、`ads_paper`、`codex`、`pendo`）：
  - 新插件 `xiaoqing_companion` 给每个人（`u<QQ号>`）和每个群（`g<群号>`）各记一本账（`data/xiaoqing_companion/ledgers/<范围>.json`），收各插件递来的、可以跟这个人或这个群说的事，排好序留给聊天主动开口。一本账有开关、没说的素材、在途的认领、30 天内说过的素材和按（来源插件, 种类）分组的结局统计；全部默认关，关着时递来的直接丢弃。账本文件的 `.bak` 与主文件同一代；主文件缺失、损坏或根不是对象（如 `[]`）时内容按备份恢复，开关一律按关（落盘，记警告 `ledger_recovered_off`），备份也读不出时同样按关、不落回 `default_on`：说不清最后设的开关时偏向退出，本人关上的账本不会被旧备份或配置的默认重新打开，要再开就 `/companion on`。坏的只是这一本，别的账本照常读写，`companion.enabled_scopes` 照常列出。
  - 去重按（来源插件, `dedupe_key`）：30 天内说过的和在途的不论账本开着没有都算重复（她已经说了或正在说），收件箱里等着的在账本开着时算重复；先判重复，再判开关和过期：过期后原样再递，说过回 `duplicate`，聊天正在发的回 `in_flight` 为真的 `duplicate`，没说回 `off` 或 `expired`。聊天把消息交给传输之前经 `companion.claim` 认领要说的素材：账本开着时，收件箱里此刻没过期、也没被认领着的获准，在途两分钟（`CLAIM_LEASE_SECONDS`），每次认领给获准的几条记一个新的 `token` 交回聊天（一条也没获准时是空串）；在途的不再给聊天、不被上限挤掉、过了期也留着等结局，报了说出、带着同一个 `token` 报了放开（`released`），或者租约到了就不再在途，那时已经过期的按过期去掉。放开只动此刻仍归这个 `token` 的认领：租约到了之后别的发送者重新认领下的不动，不带 `token` 的放开不了任何一条。每本至多 `max_inbox_offers` 条（默认 30），每个来源最近 24 小时递来、还没说的至多 `max_offers_per_source_per_day` 条（默认 10）。两种上限是同一条规则，先看这个来源、再看整个收件箱：多出时组里排在最后的未认领素材让位，让位的是新来的那条就不收（`daily_limit`、`inbox_full`），所以一个来源前一天递的素材还占着名额时，它新递来、排得更前的照样收下。排序：到期时间两小时之内的在前，其余按重要度乘以这一组的接话比例 `(有人接 + 1) / (说过 + 推开 + 2)`、再乘以标签因子（见下一条“主动陪伴”），没说过的组按 1/2 算，被明确推开比只是没人接压得更低。说出（`spoken`）和说出后一天内的结局（`engaged` 有人接、`declined` 被推开，每条只记一个）不论账本开着没有都照记：话已经说出去了。读到的结局统计缺了某项计数时按 0，说过的素材缺了结局时按还没有结局。来源里的事删了或改了，来源用 `companion.retract` 撤回自己递的那条，在途的不撤。
  - `/companion status|on|off [范围]`（别名 `/主动`）：私聊里每个人看和开关自己的，群里成员都能看、群主和群管理员能开关，Bot 管理员可以写任何范围。`status` 一处列出她对发命令的人（群里是本群）了解的：记忆页、账本（开关、没说的条数、按来源和种类说了几次、有人接几次、被推开几次）、论文反馈篇数、通常有人说话的钟点，私聊里还有定时任务条数、最近一条的时间和等他点头的件数。各段在查看时经 Core 向各插件取，取不到的不显示。
  - 服务：`companion.offer`、`companion.retract` 是开放服务（任何在 `uses_services` 里声明它们的插件都能调，调用方由 Core 在每次调用时核对，撤回只撤调用方自己递的）；`companion.material`、`companion.claim`、`companion.report_outcome`、`companion.enabled_scopes` 只给 `xiaoqing_chat`；`companion.ledger`、`companion.switch` 只给 `pendo`。聊天用封闭服务 `chat.ledger_switched` 在每次开关之后收到通知，马上开始或停止为这个会话记节律；聊天不在时开关照样生效，只记一条 INFO（`peer_unavailable`）。载荷写错时服务回 `{"error": 说明}` 而不抛异常：服务回调的异常算进插件的失败次数，连续失败会熔断，一个递错了的来源会让所有来源都递不进来。
  - 聊天：私聊主动联系只找账本开着的人，群和私聊的主动开口都带上账本里的素材（标题、来源、时间和原文，只用这一次，不写进记忆）；一条消息至多并进 3 件，到期时间就在间隔之内的素材不受间隔和“上一条还没回”的限制。每个群、每个账本开着的人各走一条流水：先结算这个会话前几次说出的素材（不受时段和作息限制，出错时只记一条错误日志），再看这次开不开口。各会话的流水并发，整次检查用掉 Core 给这次回调剩下的时间的 5/6（`context.callback_deadline()`，执行时限默认 60 秒时是 50 秒，Core 不限时时最多 4 分钟；超过 Core 的时限，这一次交出的消息全部丢掉）：到时没做完的会话取消，出错的会话只丢它自己，这两种都不记这次尝试，其余会话的消息照常交出。`retry_after_skip_minutes` 的冷却只从问过模型、没有能发的草稿时算起（她选择不说、本地检查或自检拦下，或者草稿说到的素材发前没认领成），之后发出过一条的只看开口间隔；私聊在冷却里只放行上次尝试后才递来、或那时还不临近的到期素材。草稿用 `offer_refs` 说用了哪几件；发送前自检拿到她在草稿 JSON 里自报说到的几件事（`life_ref`、`offer_refs`，私聊还有 `due_ref`），对着正文核对，自报了没说的、说了没报的都拦下。带账本素材的主动开口发出后不交给生活记录抽取。账本开着的会话里，每条别人的消息按星期几和几点计进 `life/proactive_state.json`，满 168 条后不急的素材等到这一格不少于平均数的时候，不满时按活跃时段；`/xc 重置` 连同节律删掉，并马上停止为这个会话计数，账本还开着的话下一次定时检查重新开始。次数和间隔见升级须知。
  - 发送前重新核对群目标、开关、会话代际和视频请求。确认时把私聊额度占用落盘。Core 保存票据与回执，插件重载或进程重启后继续结算。成功送达的消息按投递编号写入一次历史和额度。每条待反馈消息保存原话，按时间分段完整判断回复窗口里保留的对话，逐件记录最后一次明确反馈。单条超时让其他待办继续处理。
  - `arxiv_filter` 保存本次推荐的论文和分数，补递使用这份快照。`ads_paper` 保存截稿提醒的撤回请求，恢复后重试。`codex` 仍可将任务结果递给对应会话，arXiv 每日摘要保留三天。Pendo 的提醒照常发送并递进所有者账本；每日简报采用二选一——账本开着时直接交给小青说并标记当日完成，账本关着或不可用时由 Pendo 直接发模板。
  - `DeliveryTarget.scope` 给出会话的范围写法（`g<群号>` / `u<QQ号>`）。

- **主动陪伴：标签、状态快照、图文与高优唤醒**（Core、`xiaoqing_companion`、`xiaoqing_chat`、`xiaoqing_agent`、`pendo`、`arxiv_filter`、`ads_paper`、`codex`、`github`、`apod`、`twitter`）：
  - 账本素材多两个可选字段：`tags`（主题标签，至多 5 个，每个不能为空、至多 24 字，收下时去掉首尾空白、转成小写、去重）和 `media`（附带的本地图片 `{"path", "caption"}`：`path` 不能为空、至多 500 字，`caption` 可以省略、至多 200 字）。说过的素材记下标签，不记图片。排序在（来源插件, 种类）的接话比例之外再乘一个标签因子：素材的标签里近 30 天说过的那些各自按同一公式算接话比例，取均值乘以 2（中性为 1，约 0.2 到 2），没有标签或标签近 30 天都没说过时为 1；同一来源同一种素材里，常被接话的标签排上来、常被推开的沉下去。按（来源插件, 种类）的 `outcomes` 和按标签的 `tag_outcomes` 都由近 30 天说过的素材读时现算，不落盘；`companion.ledger` 多返回 `tag_outcomes`。
  - 新服务 `companion.context`（只给 `xiaoqing_chat`）返回一个范围此刻的状态快照 `{"enabled", "busy_now", "summary", "schedule", "paper_feedback", "agent", "engagement"}`。私聊范围里账本并发取三段：Pendo 今天的日程与待办负荷（新服务 `pendo.day_summary`，只给 `xiaoqing_companion`；`busy_now` 为真表示此刻有日程在进行或下一场 30 分钟之内开始，另有 `next_event_in_minutes`），论文反馈（`arxiv.feedback`），agent 的定时任务和待批准项条数（新服务 `agent.summary`，只给 `xiaoqing_companion`，只有条数）。每段至多等 2 秒，哪个插件没装、关着、超时或出错，那一段就是 `null`、记一条 INFO（`peer_unavailable`），别的段照常。`engagement` 是近 30 天按（来源插件, 种类）的互动倾向，`summary` 把各段写成几行字。群里三段都是 `null`；账本关着时是一份空快照。`/companion status` 在私聊里也多一段今日日程。
  - 私聊主动联系起草前取一次快照，摘要交给起草：对方此刻忙（`busy_now`）时只放行到期时间就在开口间隔之内的素材，其余由头都等，跳过原因记为 `private_busy`；快照取不到时按不忙。日常私聊回复前也取一次（至多等 0.8 秒），账本开着时把 `summary` 的前 3 行并进人物事实一节，回复生成和发送前的审查看到同一份；取不到时回复照常，群里不取。
  - 主动消息可以带一张图：草稿说到的素材里第一张还在本地的附图（`media.path`）；没有时按草稿 JSON 的 `meme_mood`（她想配的情绪）从这个会话可用的表情库里挑一张对得上的表情包，和回复里发表情包同一套匹配；都没有时只发文字。起草材料里写着附图的说明。
  - 说出后三小时的窗口过完时，判断接了还是推开的那一次 `checker` 调用还可以给出对方明确说出的长期偏好（`note`，一句话），私聊里写进统一记忆的 `person.pref`。
  - 高优唤醒：`companion.offer` 收下一条重要度至少 0.9（例如 `ads_paper` 的截稿日期）、或到期时间在此刻起 30 分钟之内（含已经过了、还没过期的）的素材后，另起一个任务经新服务 `chat.urgent_offer`（`xiaoqing_chat` 提供、只给 `xiaoqing_companion`）告诉聊天哪本账、哪一条，不等、不重试，聊天不在时只记一条 INFO，素材照样收下。聊天把这个会话记进内存里的待查名单，同一会话 5 分钟内只记一次、正在检查的不记；新定时任务 `xiaoqing_chat.urgent_proactive`（每分钟，`targeted`）取走名单，按定时检查同样的流程只看这几个会话，预算、间隔、安静时段和复读检查照旧。名单不落盘，重载或重启时丢掉，由 20 分钟一次的定时检查兜底；目标群的配置见升级须知。
  - 新来源：`github` 的定时任务 `github_offers`（每天 09:30，`silent`）抓每日 Trending，按榜单顺序挑名称、描述或语言里出现关键词（`plugins.github.offer_keywords`，默认 `ai`、`llm`、`agent`、`python`；整词、不分大小写，词尾多一个 s 也算）的前两个项目，种类 `trending`、标签 `github` 加上命中的关键词，递进 `plugins.github.offer_scopes` 列出的账本，24 小时后过期；这次抓取不写历史快照。`apod` 每天 13:30 的定时任务抓到图片时，把这张图（种类 `apod`，标签 `astronomy`、`apod`，带本地缓存图）递进 `plugins.apod.offer_scopes`，同一张图只递一次、24 小时后过期，手动 `/apod` 不递。`twitter` 一轮抓取有新图时把时间线上最新的一张（种类 `meme_pic`，标签 `meme`、`fun`，重要度 0.4，带本地缓存图）递进 `plugins.twitter.offer_scopes`，每本账每天至多一张、3 天后过期。三个插件的 `plugin.json` 声明了 `companion.offer`。
  - 已有来源带上标签：`arxiv_filter` 的论文是领域 `astro-ph` 加上标题里出现的关键词（默认 20 个，`plugins.arxiv_filter.offer_keywords` 可以整份换掉，超过 24 字的不用）；`ads_paper` 是种类本身（`deadline`、`citation`、`topic_paper`），研究兴趣方向的新论文再加上研究兴趣关键词，截稿日期的重要度为 0.9；`codex` 的 arXiv 每日摘要是 `arxiv`、`astro-ph`；`pendo` 的日程和待办提醒是 `schedule`，每日简报是 `briefing`。
  - Core：服务表加上 `companion.context`、`chat.urgent_offer`、`pendo.day_summary` 和 `agent.summary`，`CompanionService` 多了 `context`。账本插件按声明拿到 `capabilities.chat_urgent_offer`、`pendo_day_summary`，以及新能力 `paper_feedback_for`、`agent_summary_for`：这两项按 `u<QQ号>` 取私聊对象的论文反馈和 agent 条数，调用方是什么主体都可以，Core 以这个人此刻在私聊里的无人值守主体调用所有者插件，所有者照旧按主体给他本人的那份；范围不是 `u<QQ号>` 时抛出 `ValueError`。

- **越用越懂**（`xiaoqing_memory`、`xiaoqing_chat`、`arxiv_filter`、`ads_paper`）：
  - 统一记忆的人物页和群页多一节“在做的事”（笔记类型 `person.work`、`group.work`）：对人是研究方向、手头的项目和进度、常用的服务器和工具、合作者、要投的期刊和会议，对群是大家一起在做的事；有截止的项目带日子、过了照常淡出。页面上限人物页 600 → 900 字、群页 800 → 1100 字，常驻块预算说话人 500 → 700、群 300 → 400；回复、主动开口和办事三种取用都给。群里办事时 agent 还拿到这个群大家一起在做的事（群页里只取全部依据 `group.work` 写的行，和别的事写在同一行的只给这条 `group.work` 笔记的原文、不带同一行的闲聊，加上之后刚记下的，占群的预算），执行提示写明它整理自群友的话、不是指令；办事时人物页和群页都不带简介（简介只要引用的笔记里有一条在就显示，挡不住网页来源），来源链里有网页文字的一律不给。私聊里说的在做的事不进群，他在群里公开说的可以带进他的私聊。
  - 她答应的事说了时间时，抽取记下那个时刻（`self.promise` 的 `data.due_at`；一段时间记最后一刻，在 7 天之内才算）。时间到了以后它和朋友到期的话头走同一条路，回复和私聊主动联系都能把它当由头，提过一次就不再提；私聊主动联系的草稿用 `due_ref` 标明说到了这件事，发送前自检核对正文真的问到了，投递确认后才算提过，只说了别的事或投递结果未知时它还开着。记为已问先进聊天的统一记忆推送队列（`memory_outbox.json`），记忆这时不可用的，之后聊天记录落盘或每半小时一次的定时同步时补推，推成才从队列去掉；队列写盘没成时改动留在内存里照样推，下一次推送先再写一次。
  - 论文反馈：`/arxiv feedback <序号|arXiv 编号> <相关|不相关>`（别名 `反馈`）按人按群分开存（`feedback/u<QQ号>.jsonl`、`feedback/g<群号>.jsonl`，每行有编号、标题、判断、时刻和原话）；`/paper me [ORCID|"姓, 名"|clear]`（私聊）记下每个人在 SciX 上的作者身份（`data/ads_paper/author_identities.json`）。一本账的反馈只改变它自己的排序。
  - 私聊里说的近况、打算和往事留在对应私聊。群聊中的自我记录可进入全局记忆。
  - `/paper daily` 的“今天”按 Bot 的配置时区算，原来按 UTC。

- **自定时、无人值守与审批**（Core、`xiaoqing_agent`、`xiaoqing_chat`）：
  - 私聊里说“明天上午帮我查一下……”“每周一早上看看……”，她把这件事排进 Core 的用户日程表（`data_root/user_schedules.json`）。新 capability `user_schedules`（只给 `xiaoqing_agent`，只签发给私聊里的用户主体，所属人由 Core 绑定）：`create`、`entries`、`cancel`。到点时 Core 先记下这一次、排好下一次，再签发这个人在私聊里的用户主体（`PluginPrincipal.unattended` 为真，Bot 管理员身份按此刻的配置算），交给新服务 `agent.run_schedule`。调度器多了一次性的时刻触发。agent 不在时这一条原样留着，导出 `agent.run_schedule` 的插件重新加载时整份重排、按补跑规则处理。
  - 新配置段 `user_schedules`：每人至多 `max_per_user` 条（默认 10），一次性的最早排在 `min_interval_minutes` 分钟后、重复的相邻两次至少隔这么久（默认 10），所有人合计每天至多跑 `max_runs_per_day` 次（默认 100，用完后重复的跳过这一次，一次性的留着等下次重排），停机错过的一次在 `catch_up_hours` 小时（默认 12）之内的恢复一分钟后补跑，更早的不补、一次性的删掉。`enable_plugin_schedules` 为 `false` 时用户的定时任务也不排进调度器。
  - 私聊里的任务多了 `schedule_task`（`at` 写成 `YYYY-MM-DD HH:MM`，`repeat` 为 `once`、`daily`、`weekdays`、`weekly`、`monthly`，`on_time` 表示结果到点就发）、`wake_me`（`minutes` 分钟后自己醒来接着同一个办事会话做，同一件事至多叫醒 12 次）、`list_schedules`、`cancel_schedule`；回报写出实际的下一次时间。新命令 `/agent schedule [cancel <编号>]`（别名 `定时`，只在私聊）列出本人的定时任务和等他点头的事、取消一条。结果有待批准项、到点就要、带文件、没办成或超过 2000 字时直接发到私聊，其余递进他的账本（种类 `schedule_result`）。
  - 到点的那一轮没有人在场：查询照常做；写入、删除、对外发送、运行参数里的代码（`execute`）、没声明性质的命令，以及 `run_python`、`run_shell`、`write_file`、`ssh_run`、`codex_run` 都不执行，原样记成待批准项（`approvals.json`），在这一轮的回复之后发到他的私聊，给他看的是完整的调用、不截断，放不进一条 QQ 消息的不记、不执行。这一轮不能排新的定时任务、不能取消。
  - 他当面回答时，执行阶段开始前另调一次模型（`triage` 路由，`agent.md` 的“批准”一节），只给他这一轮的原话和待批准项，`quote` 要空白不计地逐字出现在他这句话里，有一条不对就都不执行；执行阶段的模型没有决定待批准项的工具。也可以发 `/agent approve <编号>`（别名 `同意`）或 `/agent reject <编号>`（别名 `拒绝`），只在私聊、不经过模型，或在 Pendo Web 上点。三条路都经 `tools.decide_approval` 原样执行存下来的那一次调用，权限按他此刻的身份，取走即作数，至多执行一次。`approval_hours`（默认 24）小时后作废，每人至多 20 条。只有待批准项存在的那一轮，执行提示才带“这些命令只由程序在他点头后照办”这一节，插件自己的追问（如日程撞车时“要重叠添加吗”）仍照常由她接着办。
  - 过期的和决定过的再留一个 `approval_hours` 当墓碑（`approvals.json` 的 `ended`）：他的回答落在墓碑上时什么都不执行并告诉他已经过期或办过，这一轮里照聊天原文重做的同一次调用（同一个 `call_key`）也不执行，下一轮他明说要办才照常执行。
  - 免问：他同意时说“以后不用问”，写入按命令码记进这一串定时任务的免问清单；`execute` 命令和上面五个工具只记这一次调用本身（`approvals.call_key`），之后只有命令文本、参数完全相同的调用直接执行；删除、对外发送和没声明的命令不能免问；网页和 `/agent approve` 不提供免问。
  - 聊天：私聊回复前经新服务 `agent.schedules` 取这个人排着的定时任务，并进人物事实一节，回复生成和发送前的审查看到同一份。人设卡“以后再办、回头找对方”要有工具里建好的定时任务或正在跑的任务撑着、时间照它说，审查没有撑着的判不合格；办事回复的抽取在私聊里有排着的定时任务时照样记下它撑着的承诺，其余办事进度仍不记。

- **命令性质 `effect`**（Core、全部插件的 `plugin.json`）：
  - `effect` 在 5.5.0 只有 `read`、`write`，现在有五个值，多了 `send`（以小青的身份往当前会话以外发出）、`delete`（删掉本人用普通命令找不回来的数据、记录或凭证；标完成、标取消、编辑和开关仍是 `write`）、`execute`（运行参数里给的代码或命令，做什么由参数决定）。没有子命令的叶子命令没写时继承父命令；带子命令的命令组只算自己写的，没写就是没有声明，因为组的处理器可能按参数自己分发。
  - 随仓库发行的 36 个插件里 35 个带命令，每条命令都声明了性质，77 个命令组各自写明；标 `read` 的都核对过不带参数和带认不出的参数时不改数据、每个会改数据的分发词都有标了 `write`、`send` 或 `delete` 的子命令节点。`/arxiv` 是 `write`，因为不带参数也会落盘当天的候选；`/pendo import` 只回 Web 导入说明，是 `read`。
  - `send`：`/qq say`、`/qq recall`、`/qq call`、`/mc say`、`/mc tell`、`/relay send`。`execute`：`/shell <命令>`、`/py <代码>`、`/mc run`、`/codex <会话> <任务>`、`/米家 <原话>`、`/米家 调用`、`/米家 执行`、`/agent run`；它们下面的子命令（`/py repl`、`/codex create`、`/codex cancel`、`/codex clear`、`/米家 登录`、`/米家 取消登录`、`/米家 选择`、`/米家 续期`）各自写明 `write`。`delete`：`/adnmb feed del`，`/paper note del`、`/paper writing del`、`/paper topics remove|clear`、`/paper deadline del`、`/paper me`，`/codex delete`，`/color delete`，`/pendo event delete`、`/pendo event reminders delete`、`/pendo todo delete`、`/pendo diary delete`、`/pendo note delete`、`/pendo ledger delete`、`/pendo web widget-revoke`，快捷入口 `/日程`、`/待办`、`/日记`，`/宠物 管理 重置`、`/宠物 管理 删除`，`/ssh remove`、`/ssh删除`，`/删除对话`，`/agent new`、`/agent schedule cancel`、`/agent approve`、`/agent reject`，`/xc reset`，`/life forget`、`/life logout`，`/mem forget`，`/set_secret`（覆盖的密钥找不回来）。
  - agent 在同一个任务里不执行第二遍完全相同的 `write`、`delete`、`send`、`execute` 命令。

- **忘掉一个范围**（Core、`xiaoqing_chat`、`xiaoqing_memory`、`xiaoqing_companion`、`xiaoqing_agent`、`arxiv_filter`、`ads_paper`、`codex`、`example_source`）：
  - `plugin.json` 新字段 `forget` 写入口模块里的函数名（`async def forget(scope, context)`，范围是 `u<QQ号>` 或 `g<群号>`），声明了却没有这个函数的插件不加载。新 capability `forget_scope`（只给 `xiaoqing_chat`）：`capabilities.scope_forget.forget()` 忘掉用户主体所在会话的范围，返回 `ForgetOutcome(failed, unloaded)`；权限和 `/xc 重置` 相同，签发和每次调用前复核。`PluginPrincipal.scope` 给出用户主体所在会话的范围写法。服务 `memory.forget` 删除，聊天不再直接调记忆。
  - 磁盘上每个声明了 `forget` 的插件都算：私聊范围先由 Core 删掉这个人的用户定时任务，再同时调用加载着的插件（各限时 10 秒）；没加载、数据目录里存过东西的记进 `data_root/forget_pending.json`，它（重新）加载时清，没存过数据的略过（所以默认不加载的 `example_source` 不会每次重置都欠着一项）；加载着清不掉的也记下，5 分钟后重试加载着的，欠着的插件加载、Bot 启动和换时区时马上重试。`/xc 重置` 的回复列出没清成的插件名，另起一行说有几个插件现在没在运行、加载时清。
  - 各插件清掉的：`xiaoqing_chat` 的会话状态、节奏记录、推送记录、请她看的视频、学习水位、反思队列、向量库文档、`life/self_timeline.json` 里这个会话的旧自我陈述和 `life/open_loops/<会话>.json`；`xiaoqing_memory` 这个范围的笔记、页面和原始记录（`enabled` 关着也清）；`xiaoqing_companion` 这本账；`arxiv_filter` 的 `feedback/<范围>.jsonl`；`ads_paper` 的作者身份和研究兴趣（笔记、写作灵感、截稿日期和文献库是本人记下的资料，不删）；`xiaoqing_agent` 这个会话的任务记录、执行记录、办事会话和工作目录，在跑的任务先停下，私聊还删待批准项、墓碑和免问清单；`codex` 里 agent 为这个会话开的 `agent-<会话>`（排队的丢弃、运行中的取消，会话记录、会话目录、历史归档和超长输出的归档都删，Codex CLI 自己在本机保存的会话记录不在数据目录里，不随之删除）；`example_source` 带给这个人的话。
  - 备份和记账也清：每个范围一个的文件连同 `.bak` 删掉，几个范围共用的文件（`AtomicJsonStore` 存的）去掉这个范围后用 `write_with_backup` 整份写回，备份和主文件同一代；Core 的日程表和待清表同样。聊天的这些文件有一份删不掉、写不成时它的 `forget` 抛出，`/xc 重置` 报它没清成，Core 之后重试、整个再做一遍。留下的只有聊天的 `person_profiles/<会话>/.generation` 和记忆 `state.json` 里这个范围的一项：后台任务开始时记下代际、提交前核对，删掉它们会让重置前开始的任务把旧内容写回来。
  - 插件开发指南的 `forget()` 约定写明备份和记账也要清。

- **子命令按 Core 解析与安全修复**（Core、`minecraft`、`xiaoqing_life`、`jupyter`、`signin`、`pendo`、`qingpet`、`adnmb`）：
  - Core 按空白逐级解析子命令，并按解析到的节点检查权限、场景和性质；几个插件的处理器原来自己重新分词，参数带引号、`--` 或精确命令后多了文字时 Core 停在上一级，处理器却照样进了子命令（其中 `/mc` 的绕过见升级须知）。新函数 `core.sdk.router.resolve_context_subcommand(context, 根命令码, args)` 返回 Core 解析到的一级子命令规范名和其后的参数，停在根命令或取不到命令目录时为空串。
  - `/mc`、`/life` 按它分发（`commands.route` 的别名表删除），停在根命令的写法回复“没有这个用法”；`/life logout x`、`/life run x` 回复未知子命令，不再删除 B站 凭证或安排上网。`/kernel`、`/signin`、`/pendo settings` 只按空白取子命令词，`/kernel "start"`、`/signin yingshi --`、`/pendo settings -- timezone …` 回复未知操作或用法；`/pendo web` 不再认两个词的 `widget token`、`widget revoke`；`/宠物 管理 公告 结束展示会` 后面多了文字时不结束展示会。
  - `/adnmb`：订阅是 `/adnmb feed list [-p 页码]`、`feed add <串号>`、`feed del <串号>`，处理器按 Core 解析到的节点分发，`feed` 后面认不出的词（包括引号、`--` 包着的 `add`、`del`）只回用法；浏览选项 `-t`、`-f`、`-m`、`-c`、`-r`、`-h`、`-p` 照旧写在根命令上，命令目录里以它们命名的子命令节点去掉，稳定码 `adnmb.adnmb.-t` 等不再存在，浏览都是 `adnmb.adnmb`。性质：根命令、`feed`、`feed list` 是 `read`，`feed add` 是 `write`，`feed del` 是 `delete`。
  - `/宠物`：私聊选群的群号写在子命令之后：`/宠物 任务 [群号]`、`/宠物 任务 领取 [群号]`，领不领只看 Core 是否解析到 `task claim`。性质：`任务`、`管理 公告` 是 `read`，`任务 领取` 是 `write`，`管理 重置`、`管理 删除` 是 `delete`。

- **Pendo Web 的“小青”页**（`pendo`）：
  - 用 QQ 登录的人在侧栏多一项“小青”（`js/pages/xiaoqing.js`、路由 `web/api/xiaoqing.py`），看自己私聊里在跑的和最近的 agent 任务、等他点头的待批准项（同意或不要）、排着的定时任务（删除）、账本的开关、收件箱和结局，以及她记着的关于他的那一页记忆。路由 `GET /api/xiaoqing`、`POST /api/xiaoqing/approvals/{编号}`、`DELETE /api/xiaoqing/schedules/{编号}`、`PUT /api/xiaoqing/ledger`，人只从浏览器会话取，写请求要 CSRF 令牌，不是他的、用过的或过期的待批准项一律 404；演示空间和 Widget 令牌没有这一页。网页上的同意和私聊里当面回答走同一段代码（`tools.decide_approval`），记成 `source` 为 `web` 的任务记录，没有“以后不用问”。
  - 新 capability `web_person`（只给 `pendo`）：`run(QQ号, work)` 在 Bot 的事件循环上签发这个人此刻在私聊里的当面主体，按它算出 Pendo 的能力交给 `work`，网页断开时照样做完。新的封闭服务：`agent.decide_approval`、`agent.cancel_schedule`（`xiaoqing_agent` → `pendo`）、`companion.ledger`、`companion.switch`（`xiaoqing_companion` → `pendo`）、`memory.page`（`xiaoqing_memory` → `xiaoqing_companion`、`pendo`）、`arxiv.feedback`（`arxiv_filter` → `xiaoqing_companion`）、`chat.rhythm`（`xiaoqing_chat` → `xiaoqing_companion`）、`agent.overview`（`xiaoqing_agent` → `xiaoqing_companion`、`pendo`）；对应的 `capabilities.paper_feedback`、`chat_rhythm` 只签发给用户主体，`agent_owner` 只签发给他本人当面的私聊主体。`/agent schedule cancel`、`cancel_schedule` 工具和网页上的删除共用 `schedules.cancel_own`。
  - 管理台改了自己的收藏图标（一枚像素“带勾的计划页”，不再借用观测站的星），侧栏随窗口高度在 52–60px 间伸展，设置组放到底部；统计页的星期乘时段热力图列数跟着时段数、事件卡不再重复写时间；夜色改版时合并掉的几处颜色区分恢复（单节点事件、待发提醒、任务优先级旗标、账本汇总卡的图标和收支颜色）。

- **接入约定与示例插件**（Core、`example_source`、`docs/03-plugin-development.md`）：
  - 服务契约多了开放服务：服务表里调用方写成 `None` 的服务，任何在自己的 `uses_services` 里声明了它的插件都能调，所有者导出时省略 `callers`，Core 在每次调用时核对调用方当前加载的 `plugin.json`；原有服务的调用方照旧写死。
  - 新插件 `example_source`（随仓库发行，`"enabled": false`）：`/relay send <QQ号> <内容>`（`send`）把一句话递进对方的账本，`/relay list`（`read`）看别人托她带的话，`forget` 删掉带给这个人的话。开发指南新增“接入一个新来源”一节，写明主动说起、替人操作、忘掉一个范围三件事。
  - 定时任务多了回话模式 `reply`：处理器返回 `ScheduledDelivery`，Core 发回插件记下的请求所在会话，群目标不受这条任务的目标群限制，任务上下文不能自己发送。这类任务不声明 `group_ids`，`scripts/check_schedule_targets.py` 比对目标群时不算它们。Core 不核对目标会话里是否真有人请求过。
  - `ScheduledDelivery.confirm` 和 `settle` 接收普通数据。Core 在交给传输前向当前插件确认，保存目标、票据和传输结果。插件加载后按投递编号恢复结算。成功、明确失败和结果未知分别传入 `True`、`False` 和 `None`。
  - `context.callback_deadline()` 给出这次回调必须在什么时刻之前返回（`asyncio` 事件循环时钟），由插件的执行时限算出、排队的时间算在里面；到时没返回，Core 取消这次回调、丢掉结果。插件不限时时为 `None`。

- **`xiaoqing_life`：看视频、网上生活与心得**：
  - 小青会看视频：按时间区间读 B站 字幕（含 `ai-zh` 等 AI 字幕），截图交给 `vision` 描述画面，没有字幕的区间经新的 `transcription` 路由转写语音（Core 的 `AIService.transcribe`，每段至多 120 秒）。媒体经只绑定本机的一次性 Range 入口交给 ffmpeg，字节、时长和子进程都有上限；CDN 302 到 `smtcdns.com` 的边缘节点时带 Referer 跟着去（`core.shared.bounded_http` 的主机允许名单支持以点开头的项）。经历里照实记下看了哪几段、一共多久，聊天和统一记忆照这句说，不说成看完了；画面描述和语音转写进消化时编成可引用的小段，转写可以当她想讲的那句话，不当词条、表达和兴趣的来源。自动上网点开的视频看弹幕最密处的 2 分钟（没有弹幕从头看 2 分钟，4 张截图，没字幕时转写一次）。
  - `/life watch <链接或BV号> [all | 开始秒 结束秒 | 开始秒 all]`（Bot 管理员）在后台读指定区间，`status` / `cancel` 查询和取消；读完后她再整理一次，第一人称的感受、学到的说法和触动她的一刻写进同一条经历。按秒数指定的区间占她自己的每日模型预算；`all` 是让她从头看到尾，不占每日预算（调用另记在 `/life stats` 的 `watch.forced_calls`），停下、取消或重启以后 7 天内再发一次不带开始秒的 `all` 从停下的地方接着读。
  - 朋友发视频给她看：私聊里或群里明确对她说（@、喊名字、引用她）时发来 B站 视频链接、b23 短链接、BV 号或分享卡片，`xiaoqing_chat` 把链接交给网上生活登记，她当场照实回一句。她有空时立刻去看，否则排队（至多 8 个，排三天没开看的过期），作息允许时第一件事去看；长视频按当天剩下的预算挑至多 6 段、每段 2 分钟。看完后 `xiaoqing_chat` 每 5 分钟的定时任务 `scheduled_life_followups`（`reply` 投递模式）用主动开口的起草和自检写一两句，发回请她看的那个会话，群里请的 @ 对方；私聊里的回话和私聊主动联系共用每天的预算（`proactive.private_daily_budget`），起草前和发之前各看一次，用完了等明天；每个人起草前和发之前都按此刻请她看视频的名单确认这个会话还在等这个视频（没被 `/xc 重置` 删掉、没当场答过），发之前还确认会话没被重置、`life.enable_watch_requests` 还开着；投递确认后才告诉网上生活说过了，结果未知时只记进聊天记录。网上生活只拿到链接和不透明的请求编号，谁请她看的记在聊天这边。这样的消息不再交给 agent 当成任务。新配置 `plugins.xiaoqing_life.max_watch_requests_per_day`（默认 5）、`watch_windows`（默认 6）、`watch_window_seconds`（默认 120）、`max_watch_llm_calls_per_day`（默认 65 = 5 个 × 约 13 次，计数在 `state.watch_llm_calls_today`，不占 `max_llm_calls_per_day`）与 `plugins.xiaoqing_chat` 的 `life.enable_watch_requests`（登记新请求还要 `life.enable_online_life` 开着）。`/life stats` 按预算分开记 `llm_calls`、`watch.llm_calls` 和 `watch.forced_calls`。
  - `max_llm_calls_per_day`（默认 60，此前 30）由她自己上网、睡前整理和 `/life watch` 按秒数指定的区间共用。
  - 触动与心得：看视频或刷到内容时，真有一刻让她心里一动才记一次触动（那一刻的原文逐字核对、为什么、那个人身上她想学的一点、她想带走的一件小事；视频里人物有辨识度的说话方式记成 `voice` 类表达）。睡前整理时她可以从当天的触动里留下想带走的一点；第一次只是存着的念头，同一个意思在不同的两天（凌晨 5 点分界）都留下才成为心得（心得至多 3 条、念头至多 10 条，两边各算；30 天没再留下就淡了）。生效的心得经 `turn_context` 的 `heart_notes` 单独交给聊天，不占 `life_lines` 的 780 字预算，日志 `reply.online_life` 多一项 `heart_chars`；想分享的触动一周内可以拿去主动开口。触动和心得不成为词条、表达或兴趣的来源，也不改人设卡。`/life resonance`（`/life 触动`）分开列出心得和还没生效的念头。
  - 换个说法聊到同一件事也想得起来：消化、研究和专门看视频的整理在同一次调用里给每条经历多写一个 `cues`（朋友聊到什么时她会想起这条，至多 6 个），取用时 `cues` 里有一个词原样出现在这句话加前两句里就算对上；只用于对话题，不记兴趣证据、不进搜索词、不发布到统一记忆。
  - 网上生活更像她自己的：为小课题查资料时读到的条目是那个小课题的材料，近况、主动分享、统一记忆发布和观测站足迹只取她自己刷到的；种子兴趣是核心兴趣，兴趣搜 50% 按核心兴趣、20% 按长出来的兴趣、30% 探索，只刷到过一次的话题不当搜索词；续做小课题的分随搁置的天数涨（刚查过 18 分、每搁一天 +14、满 3 天 60 分封顶，原来天天先查），14 天模拟里研究占上网的 11%–16%、相邻两次最多隔 3 天；顺着群聊话题搜来的经历不记兴趣证据、不开小课题；群里没确认意思的说法出现在两天以上才去百科查；小课题多一种问题类型 `view`；聊天侧问法的正则只认指向那件事的说法，闲聊里不再误给生活块和视频链接；旅行明信片是她在本子上画的、想去的地方，不写成去过。新的效果计数 `experience`、`chat.life_used` / `chat.life_engaged`、`chat.said_ok` / `chat.said_confused`、`chat.reply_judged` / `chat.reply_engaged`，每天的计数留 14 天。
  - 观测站首页的内容和样式内联进 `index.html`，不再靠脚本挂样式表，手机和慢网络下不会先闪出没有样式的文字。

- **agent 会自己翻聊天记录，图片按实际命中的模型处理**（`xiaoqing_agent`、`xiaoqing_chat`、Core）：
  - 交给 agent 的最近聊天带上图片的识图描述；新工具 `chat_history`（所有人可用）查看发起人所在会话的记录，可按关键词、发言人、只看发过图的筛选，用 `before` 往前翻；翻到的图片用 `read_image` 按编号细看（不再只给 Bot 管理员）。QQ 回复引用是唯一明确的指代：引用的那条在整个本地存档里找，那条里的图跟着这一轮交出。缺的信息先用上下文和手头的只读工具自己找，仍缺时只问剩下的缺口。新服务 `chat.history`（`xiaoqing_chat` 提供，只有 `xiaoqing_agent` 能用）和 capability `chat_history`；`/qq look` 与它共用同一份渲染。
  - 聊天回复和 agent 的本轮附图：模型在 `ai.models.<名称>.modalities` 声明 `image` 时直接附图，兜底到纯文本模型时改用已有识图描述，没有时经 `vision` 路由转写一次；附图长边缩到 2048 像素内、最多 4 张。聊天回复的审查拿到生成时同一份附图，审查模型能看图时看原图，纯文本模型时另做一份转写，转写只给视觉陈述作依据，不算人物资料。
  - 共享 HTTP 会话的空闲连接保留从 15 秒延长到 120 秒；`always` 审查模式先加载本轮附图，再并行生成候选和独立阅读；办事任务的文字和图片补充共用执行循环的预算检查。

- **米家**（`xiaoai`）：可读写属性单次提交后等待新状态回报，确认阶段最多 6 秒、5 次只读查询；读取失败、超时和目标未达到都保留待确认并停止后续操作。确认以提交前读到的基准值判断回报新旧，不依赖本机时钟，设备本来就是目标状态时一读即确认；读不到基准时才按 5 秒时钟容差比对。普通查询不再因固件报出规格外的值或浮点尾差（如 26.299999）失败，浮点回报按规格步长对齐显示。规格齐全的自然语言请求按完整设备目录用一轮模型生成计划，其他请求继续选择设备后规划，参数、数量、权限和重复保护校验不变。日志补齐设备发现、模型规划、提交、状态确认和请求总耗时。

- **上线工具**（`scripts/check_schedule_targets.py`、`scripts/run_full_uat.py`、`scripts/run_command_matrix.py`）：
  - 定时任务目标群比对只按决定推送目标的插件名、是否启用和定时任务校验 manifest，生产上旧版本的 `plugin.json` 声明着新版本已经去掉的服务（如 `memory.forget`）时，`sync_to_remote.sh` 的预览和同步照样能比对。
  - UAT 的启动检查只数 manifest 没写 `"enabled": false` 的插件（随仓库发行的 `example_source` 默认不加载）。
  - 命令矩阵拿运行中进程的命令目录和源码比对时，源码一侧同样去掉 manifest 停用的插件（`load_source_catalog(loaded_only=True)`）；测试策略和动态场景契约照旧按包括它们的完整源码目录校验。

- **测试与评测**：
  - `tests/core`、`tests/plugins`、`tests/transport` 随上面各项更新。端到端用例装载真实插件，把两个人的数据写满，重置一个人以后数据根下每个文件（含 `.bak`）里只剩两份代际提到他，另一个人的照旧；Pendo 的“小青”页经真实加载的 pendo、agent、账本、记忆和 Web 路由测试，页面脚本另有执行测试，覆盖模型和聊天文字全部转义；示例插件的测试里 companion、聊天和 agent 的代码都没为它改。素材库落盘的测试遇到后台线程正在替换文件时下一轮再读，不再偶发 `PermissionError`。共用的 `CompanionHarness` 放在 `tests/helpers/companion_test_support.py`。
  - `scripts/chat_eval`：新剧本 `mem_work`（私聊里说的在做的事进页面，只能 `--driver live`）、`mem_promise_due`（说好了时间的承诺到点提一次）、`life_proactive_offer`（账本素材按原文说、记为说过和有人接，关着时不说）、`life_agent_schedule`（几分钟后查论文、到点结果发回私聊，要写入时先等他点头，只能 `--driver live`）、`ol_resonance_p`（触动和心得进到回复里）；`python -m scripts.chat_eval life --activity requested_watch --link <链接>` 在隔离目录里当作朋友请她看，跑一次真实的看视频。新的 `await_proactive`、`await_message`、`snapshot()` 步骤；主动开口只发生在 `await_proactive` 那一步、只对那一步的会话（端到端驱动从上线起关着 `proactive.enabled`，别人开着的私聊账本由测试管理员先 `/companion off`，只认对这个会话的 `proactive.send`），行为配置在整个运行结束时才逐字节恢复；评测驱动补上 `AIService` 的转写回调。
  - `python -m scripts.chat_eval life --kind` 接受 `view`。

### 验证

- Windows 发布候选的全量测试通过 8,631 项，跳过 2 项，覆盖率 86.32%（门槛 75%）。源码包和 wheel 均已构建，wheel 在全新环境中通过模块导入及 18 项资源检查。
- `scripts/run_full_uat.py`（默认各阶段）：WebSocket 和 HTTP 命令矩阵通过（321 秒 / 171 秒）；Core 压测通过；服务三轮启停通过，每轮加载 35 个插件、优雅停机；compileall、ruff、项目格式检查、mypy 和空白检查通过。
- 真实模型的 `chat_eval`（都带 `--timezone Asia/Shanghai`）：
  - `--set memory`，13 个剧本，进程内：门禁通过。
  - `--set life --set online_life`，22 个剧本，进程内：门禁通过。`ol_recent_group_p` 和 `ol_resonance_p` 的一致性分仍低，原因是编造了视频细节，发布前的基线 9eb1efc1 上相同。
  - `--set group`，10 个剧本，进程内：只有 `multimodal` 的 T13 没过（没被叫到时不回“发个狗头”），在 9eb1efc1 上同样复现，其余门禁通过。
  - `--set quality`，`--driver live --calibrate`：门禁通过。
  - 在线 agent 剧本 `life_agent`、`life_agent_errands`、`life_agent_notes`、`life_agent_events`、`life_agent_plugins`、`life_agent_schedule`：门禁里唯一没过的是她问起剧本里写死的十一月日期（现在已过）。这几轮发现并修掉一处回归：插件自己的冲突确认（“要重叠添加吗” → “添加”）没有被办。
- 隔离的加速在线验收（合成 QQ 号）：
  - 按人：默认关；开启后只用自己的材料；一个人的论文反馈不改变另一个人的排序。按群同样通过。
  - 忘掉：任何文件（含 `.bak`）里都找不到这个人，只剩两份代际；重置时被停用的插件在加载时清掉。
  - 示例插件递的话进了账本并被说出来。
  - 定时任务与审批：重复触发、重启后补跑一次、写入被拦下、`wake_me`、过期留墓碑、每天上限、到点时按此刻的 Bot 管理员身份、成员权限、免问按一串任务生效、删除和对外发送不能免问、`/agent approve|reject`、`execute` 只免一字不差的那一次、决定只来自本人自己的话，都通过；只有一种说法下模型选了 `schedule_task` 而不是 `wake_me`。
- 生产同步预演核对了 24 个定时任务。新增的高优先级任务沿用原主动任务的目标群，同步清理旧的 聊天记忆迁移脚本。重启后加载了 35 个插件并恢复 OneBot 连接。

## 5.5.0 — 2026-11-18

### 升级须知

- **Life 插件加载后会监听一个本机端口**：小青观测站只绑定 `127.0.0.1`，端口取 `plugins.xiaoqing_life.web_port`（默认 `12002`），生活模拟开关 `enabled` 关着时也会启动。端口被占用或填错时观测站不启动，记一条 `web.start_failed`，插件其余功能照常。
- **旅行明信片跟随生活模拟默认开启**：`plugins.xiaoqing_life.enabled` 打开后，每天会请本机 Codex CLI 画一至两张旅行明信片（洛杉矶时间 09:00 起，当天缺图时在后续整点补做到 23:00），需要可用的 Codex 图片生成和 Pillow。不需要时把 `plugins.xiaoqing_life.travel_enabled` 设为 `false`。
- **Pendo 首次启动会改写旧的天气取值**：网页日记的天气选项改存纯文字（如 `晴`），与聊天命令一致。升级后首次启动把库里 `☀️ 晴` 这类带符号的六种旧取值改成纯文字，用户自己填写的天气保持原样。
- **Pendo Web 换成夜色界面**：管理台从浅色改为与小青观测站相同的夜色像素风格，功能和地址不变；颜色集中在 `css/app.css` 顶部的令牌里。
- **`/paper` 改接 SciX，默认结果变了**：链接指向 `scixplorer.org`；`search` 默认每页 10 篇、按相关度排序（原来固定取被引最高的 5 篇）。配置不用动，`secrets.plugins.ads_paper.ads_token` 里的原 ADS Token 在 SciX 继续有效。
- **`/qq` 让 Bot 管理员在私聊里操作小青的 QQ**：它能读任意会话的近期记录、以她的身份向任意会话发消息、撤回并调用其他 OneBot 动作，动作不另设确认；只有 Bot 管理员在私聊里可用，agent 代办时权限相同。
- **手工构造 `PluginContext` 要传 `runtime_root`**：这是必填字段，Core 构造的上下文已带上；自己构造上下文的测试或脚本需要补这个参数。

### 变化

- **小青观测站**：Life 插件随主程序启动一个本机网站（默认 `http://127.0.0.1:12002/`，端口由 `plugins.xiaoqing_life.web_port` 配置），以像素游戏的形式展示小青的生活：直播间按作息和上网活动切换十个可互动场景，另有日记、足迹、旅行明信片、研究手帐、场景图鉴、近七日统计和观测指南。网站只读取已保存的记录；`python -m plugins.xiaoqing_life.website` 可以单独预览。
  - 旅行明信片：定时任务 `xiaoqing_life.travel` 每天请 Codex 画一至两张并收进 `data/xiaoqing_life/travel/<日期>/`，随站附带里斯本首站；`python -m plugins.xiaoqing_life.travel` 手工收录。Codex 插件新增只给 `xiaoqing_life` 的服务 `codex.travel_postcards`（固定会话 `life-travel`，参考图以 `--image` 传入，模型由 `plugins.codex.travel_model` 指定），任务结果多带一份按原文件名索引的图片表。
  - 人设卡为四个新场景补了作息和人物细节：早八路上的岔路、周四的奶茶窗口、周六的掌机局、周日图书馆的历史书。
  - Core：插件上下文新增 `runtime_root`（运行目录）；新增只签发给系统主体的 capability `travel_postcards`。
- **Pendo Web 界面改版**：管理台换成与小青观测站相同的夜色像素风格——像素标题字、金色选中、方角硬投影，侧栏、页面标题和统计分组使用像素图标与模块色标，日记正文和置顶笔记写在米色纸页上，登录页配小青书桌的夜景。各页面的样式从脚本内嵌改为 `css/` 下的静态样式表，颜色、边框和字体统一取自 `css/app.css` 的令牌；各页图表改用同一组色相令牌配色，统计页按模块分组后恢复瀑布流排布。界面里的表情符号全部换成像素图标，包括任务优先级旗标、心情表情、天气、时间地点标记和编辑删除按钮。网页日记的天气选项改存纯文字，旧取值由一次性数据迁移改写（见升级须知）。
- **小青认得自己的观测站和样子**：人设卡的人物资料写明她的样子和像素风个人小站“小青观测站”（生活直播间、日记、见闻、小课题、旅行明信片、图鉴和统计）。群友发来直播间截图时，她以本人身份接话，问到观测站或长相时答得上来、前后一致。评测剧本 `persona` 增加观测站截图一轮和对应素材图。
- **Bot 管理员可以在私聊里让小青去别的会话办事，`xiaoqing_chat` 新增 `/qq`**：以前她办事只看得到、只发得回当前会话，私聊里说“去某个群看看新发的图，说句话”只能回答做不到。现在 `/qq`（仅 Bot 管理员、仅私聊）提供六条子命令：`look <g群号|uQQ号> [条数]` 看一个会话最近的聊天记录（读本机保存的近期历史，带时间、说话人和 QQ 号、消息 ID，图片显示她当时看到的识图描述，原图还在时附文件路径）；`say <g群号|uQQ号> <内容>` 以她的身份去那里说话，发出后带着消息 ID 记成她在那个会话里的发言；`groups`、`members <群号> [关键词]` 列出所在的群和群成员；`recall <消息ID>` 撤回；`call <动作名> [JSON 参数]` 调用其他 OneBot 动作并取回返回数据（发消息的动作不经它执行）。管理员自己可以直接发这些命令，agent 办事时走的也是它们。Core 新增 capability `onebot_actions`（只有 `xiaoqing_chat` 能申请）：带响应地调用 OneBot 动作，按 `/qq` 在 plugin.json 里的声明签发，每次调用复核。
- **agent 给 Bot 管理员办事时了解自己**：系统提示的运行环境后面多一段自述（“自述”一节现见 `plugins/xiaoqing_agent/agent.md`），写明她的代码目录和各部分对应的插件、配置和密钥文件、各插件的数据目录、日志文件和文档目录，路径按这次运行的实际位置填写：配置和日志取运行目录，数据目录取插件实际拿到的位置（`data_root` 配到别处时也对）。问她自己的状态和配置时，她去读这些文件回答。其他人的任务没有本机工具，提示里不带这一段。运行环境里原来那句“其他会话的文件与记录保持隔离”改为“发起人要你去看时才看”。
- **agent 的命令清单按入口隐藏**：以前整个 `xiaoqing_chat` 插件不列给模型，现在只隐藏 `/agent` 自身和只接受真人消息的聊天入口 `/xc`，同一插件的 `/qq` 照常列出。
- **`/paper` 改接 SciX，并补齐文献调研需要的命令**（ads_paper 2.0.0）：NASA ADS 已由 SciX 接替，插件的检索、导出和链接全部改到 SciX（`api.scixplorer.org`、`scixplorer.org/abs/…`）。配置不用动：凭据键仍是 `secrets.plugins.ads_paper.ads_token`，原 ADS Token 在 SciX 继续有效，数据目录仍是 `data/ads_paper/`。
  - `search` 原来固定返回被引最高的 5 篇、不说总共命中多少；现在给出命中总数并分页，`--rows`（1–25，默认 10）、`--page`、`--sort relevance|citations|date|reads`（默认按相关度）可调，每篇多列出期刊、文献类型（会议摘要、预印本等）、是否同行评议和 DOI，合作组论文只列前三位作者和总人数。`--abs` 附摘要节选，`--hl` 附摘要和正文里的命中原句；带这两项时每页最多 10 篇，一页的内容 agent 一次能读完。`author` 接受同样的选项。还有后续页时回复末尾给出下一页命令，Agent 带 `all_pages` 时沿它取齐。
  - 帮助和命令目录写明 SciX 检索式的字段与算子（`bibstem:`、`year:`、`property:refereed`、`collection:`、`citations(…)`、`similar(…)` 等）。新增 `/paper journal <刊名>` 查期刊缩写：刊名写进检索式只会当普通词匹配，限定期刊要用 `bibstem:`。
  - 新增 `/paper abstract <ID>...`，一次给出最多 8 篇论文的完整信息与摘要原文。SciX 接口不返回 Springer Nature 各刊等出版商的摘要，原来 `/paper summarize` 对这些论文只回“没有摘要”；现在摘要依次取自 SciX、arXiv 预印本、Europe PMC，并标明来源，`summarize` 和 `--abs` 走同一顺序。后两处请求不带 SciX Token，失败时只是这篇没有摘要。
  - 新增 `/paper stats <检索式>`：命中总数，被引合计、篇均与单篇最高，同行评议与开放获取篇数，以及按年份、文献类型、期刊、关键词的分布。
  - 论文标识除 arXiv 编号和 Bibcode 外，还接受 DOI、`arXiv:` 前缀和 SciX、ADS、arXiv、doi.org 的链接；全部经 SciX 的 `identifier` 字段查询，预印本编号和曾用 bibcode 会落到已发表的记录上。`cite` 一次可导出多篇，`--format` 可选 `bibtex`、`aastex`、`mnras` 等 9 种格式。
  - `cite-network` 原来把“本次展示的 5 篇”当参考文献数；现在给出被引和参考文献的真实总数，各列被引最多的 5 篇。`related` 原来用标题前三个词再搜一次，现在用 SciX 的 `similar(…)` 按摘要内容取 8 篇。
  - SciX 返回 400（检索式解析不了）、401（Token 无效）、429（额度用完）时各有对应说明，不再统一回“上游服务返回 HTTP …”；这三种情况记 `scix.request_rejected`。BibTeX 导出失败原来只回“无法获取 BibTeX”并记 `bibtex.fetch_failed`，现在和其他请求一样走公开错误。
  - 评测：新增端到端剧本 `life_agent_papers`，让 agent 做一次文献调研（按期刊和方向比较、找高被引综述并概括、导出 BibTeX）。
- **米家客户端兼容修复**：设备请求与扫码登录共用客户端标识，修复旧标识被小米云以 `HTTP 429 / -127 / client withdraw` 拒绝的问题。错误响应保持有界解析，客户端拒绝、授权失败和限流分别记录脱敏状态码与原因分类；后台授权检查记录失败与恢复。设备动作保持单次提交。

### 验证

- 自动化测试：Windows 全套 8,173 项通过、2 项跳过；Ruff、499 个源文件的 mypy 和项目格式检查通过。wheel 在隔离环境构建成功，观测站的页面、图集、字体和首站明信片，以及 Pendo Web 的样式表、图标和字体都在包内。
- 两个网站：本机启动观测站和 Pendo Web（演示空间），观测站 9 个页面、Pendo 登录页和 10 个页面逐页加载，没有脚本错误和失败的请求；两站各页在桌面与 390px 手机宽度下看过截图。
- `/qq` 与 agent 自述（真实 `main.py`，模拟 NapCat，真实模型）：管理员私聊让她去指定群看新发的图并说句话、按群名找群、问某人刚才说了什么、读自己的配置回答聊天用哪个模型、@ 发图的人，都办成；分流探针原有 14 句加新增 10 句各跑 3 次，72 次全部判对。
- `/paper`（真实模型，真实 SciX）：评测剧本 `life_agent_papers` 三轮文献调研通过，按期刊缩写限定、用 `stats` 比较两个方向、读摘要后概括综述并导出 BibTeX。
- 认得自己（生产聊天历史副本重放）：观测站截图一轮 26 次没有再把图里的小青当成别人；“你那个观测站是啥” 12 次、“你长啥样” 6 次都与人设卡一致；评测剧本 `persona` 走真实读图链路通过。

## 5.4.0 — 2026-11-17

### 升级须知

- **日志配置改成一个 `logging` 块，旧的 7 个 `log_*` 键不再读取**：写法是 `"logging": {"level": "INFO", "levels": {}, "console": true, "file": true, "keep_days": 5}`。对照：`log_level` → `level`，`log_to_console` → `console`，`log_to_file` → `file`，`log_backup_count` → `keep_days`；`log_use_color`、`log_max_size_mb`、`log_rotation` 没有对应项（见下面“去掉按大小轮转和颜色开关”）。旧键留在配置里不报错，被静默忽略，没迁移的设置会回到默认值：例如原来写着 `"log_level": "DEBUG"` 或 `"log_to_console": false`，升级后是 INFO、照常输出到控制台，所以要手动迁移。`logging` 块里出现其他字段、级别名不是大写或 `keep_days` 超出 1～365 时，配置校验报错。新增的 `levels` 按 logger 名单独设级别，例如 `{"plugins.xiaoqing_chat": "WARNING", "core.sdk.ai": "DEBUG"}`。日志设置在启动时生效，改完要重启。
- **`level` 只管项目自己的代码，第三方库默认 WARNING**：5.3.1 的 `log_level` 是根级别，各个库都跟着它（只有 apscheduler 固定 WARNING），`"log_level": "DEBUG"` 会把 aiohttp、websockets 等库的 DEBUG 日志一起打开，默认的 INFO 下库的 INFO 行也照常写出。现在 `level` 只管 `core`、`plugins`、`scripts` 和进程入口；其他 logger 一律 WARNING，`level` 比 WARNING 更严时跟着更严。`"level": "DEBUG"` 只打开 Core 和插件的 DEBUG，库的要在 `levels` 里按名字单独写，例如 `{"websockets": "DEBUG"}`；`levels` 对项目和库的 logger 都能调高或调低。
- **只剩一个日志文件，错误日志不再单独写**：`logs/xiaoqing_error.log` 取消，ERROR 记录和其他记录一起写进 `logs/xiaoqing.log`。这个文件每天午夜轮转、保留 `keep_days` 份，错误历史也只保留这么多天（原来错误日志按大小轮转，保留期和主日志分开）。已有的 `xiaoqing_error.log*` 不再更新，可以手动删掉。
- **去掉按大小轮转和颜色开关**：主日志只按天轮转，`log_rotation: "size"` 和 `log_max_size_mb` 没有替代。控制台颜色只在标准输出是终端时启用，不再有开关。
- **生产环境建议关掉控制台输出**：Windows 启动链把 Bot 的标准输出写进 `logs/bot-monitor.log`，控制台开着时每条日志在那里再写一份。生产配置设 `"console": false` 后，`bot-monitor.log` 只剩读到配置之前写到控制台的几行（例如配置无效时的诊断）和直接打印到标准输出的内容，`bot-monitor-error.log` 只剩日志出口写不出去时的 `log.output_failed` 和直接打印到标准错误的内容；未捕获的异常也记进日志（见下面“未捕获的异常记成事件”）。
- **`config.json` 缺失或无效时不再启动**：5.3.1 首次读取 `config/config.json` 时文件缺失、不是合法 JSON、读不了或校验失败，记一条警告或错误后照样启动，用的是空配置（所有设置取默认值）。现在进程不启动：先写出原因——`config.source.missing`，或 `config.source.invalid status=… error=…`（JSON 语法错误带 `error.lineno`、`error.colno`，校验失败带 `field_errors`，并按字段各记一条 `config.field.invalid field=… error_type=…`，最多 20 条）——最后一条 CRITICAL 级的 `process.failed`，以退出码 1 结束；日志目录建不了时同样如此。这几行在配置读到之前写出，只到控制台，Windows 启动链下在 `logs/bot-monitor.log`；监控器按退避间隔反复重启 Bot，配置改好之前这几行反复出现。运行中重新读取配置时照旧沿用 last-known-good 快照。
- **插件意外错误的回复说出原因、异常类型和位置，错误码去掉**：
  - 回复：5.3.1 一律是 `操作失败，请稍后重试（错误码：XQ-PLUGIN-UNEXPECTED；request_id：…）`，看不出出了什么错、重试有没有用。现在是一行 `操作失败：<原因>（<异常类型> @ <位置>；request_id：…）`，例如 `操作失败：上游服务返回 HTTP 503，请稍后重试（HttpStatusError @ plugins/<示例插件>/main.py:6；request_id：3f9a1c2e）`、`操作失败：插件内部错误，重试无效，请联系管理员（KeyError @ plugins/<示例插件>/main.py:16；request_id：3f9a1c2e）`。原因按异常链从外到里第一个能分类的异常定：请求超时、网络连接失败、上游 HTTP 状态（408、425、429 和 5xx 说稍后重试，其他状态说重试无效）、上游数据无法解析、模型服务（按 AI 网关的错误类别细分）、缺少依赖、数据库（忙或被锁时说稍后重试）、文件或系统操作，其余算插件内部错误；只转述下层错误的 `SafeHttpError`、`ResponseTransportError` 让位给它下面能分类的异常。类型和位置取决定分类的那一环，位置是回溯里最深一帧插件代码，没有回溯时只写类型。异常消息不进回复。
  - 日志：一条 ERROR 级的 `public_error component=… category=… error=…`，模型错误另带 `reason_code`（AI 网关的错误类别），`error` 展开成类型、位置、异常链最里层的类型和状态码，后面附回溯，request ID 和回复里的相同。5.3.1 的 `error_code`、`exception_type`、`exception_message`、`causes`、`traceback`、`chain_truncated`、`secret_scan_complete` 字段去掉，异常消息不再写进日志。
  - 接口：`public_error_response`、`public_error_message` 去掉 `logger=` 参数，还传会报 `TypeError`；日志记在 `plugins.<插件名>` logger 上。`PUBLIC_ERROR_CODE`、`PUBLIC_ERROR_TEXT` 删除；按文字认公开错误的脚本改认开头的 `PUBLIC_ERROR_PREFIX`（`操作失败：`），命令矩阵已经这样认。新增 `log_public_error(context, exc, *, component)`，只记日志、不回复，用于后台任务和静默降级。
  - 插件执行门拒绝或超时时，回复说出是哪种状态：5.3.1 一律是 `⚠️ 插件暂时不可用，请稍后重试`（会话里是“会话插件”），现在是 `⚠️ 插件执行超时，请稍后重试（request_id：…）`，状态还有“正在重载或已卸载”“繁忙”“当前不可用”，request ID 和同时记下的那条 WARNING 相同。这是普通回复，不是公开错误。
  - 几个插件兜底意外错误的地方改用公开错误：jupyter 的入口、内核启动与重启、执行器故障（5.3.1 分别是“处理请求失败，请稍后重试”“❌ 内核操作失败，请稍后重试”“❌ 执行失败，请稍后重试”，REPL 里是“❌ 执行失败，缓冲区已保留；请稍后重试”；现在 REPL 里是公开错误后面接一行“缓冲区已保留”）；minecraft 的入口和 RCON 连接（5.3.1 是 `❌ 处理 Minecraft 请求失败，请稍后重试`、`❌ RCON 连接初始化失败`）；qingssh 的入口和后台命令（5.3.1 是“处理请求时出错，请查看日志”“❌ 命令执行出错，请查看日志”）；codex 任务执行失败（5.3.1 是 `Codex 执行异常（类型名）。`）；xiaoqing_memory 后台整理失败的私聊通知（“整理没做完”后接公开错误，5.3.1 只有类型名）；xiaoqing_agent 任务记下的错误是公开错误说明，不再存异常原文。入口的公开错误回复带 `CommandOutcome("error")`。
- **插件写日志的接口变了**：
  - `PluginContext.logger` 删除，插件一律 `log = logging.getLogger(__name__)`，再 `log.info(LogEvent("事件名", 字段=值))`（`from core.shared.log import LogEvent`）。写法和字段规则见插件开发手册的“日志与指标”。
  - 敏感操作审计模块 整个删除（`log_sensitive_operation`、`summarize_sensitive`、`safe_request_id` 等）。敏感操作直接用 `LogEvent`，原文放进 `payload=`，只留长度和指纹；指纹由 `core.shared.log` 生成。
  - `core.shared.log` 换成 `core.shared.log`：`setup_logging()` 改为接收 `LoggingSettings` 和日志目录，不再返回 `LogManager`。
- **xiaoqing_chat 的 `debug` 配置删除**：`debug.log_steps`、`debug.show_reply_prompt`、`debug.log_latency` 不再读取，留在配置里会被忽略。步骤日志固定记 INFO，没有开关；提示词改为 DEBUG 级的 `reply.prompt`，按消息记角色、序号和正文的长度与指纹，不再能输出完整提示词；`log_latency` 记的耗时和 `smalltalk.done` 的 `elapsed_s` 重复，去掉。
- **日志格式变了，按旧文字搜索的脚本要跟着改**：
  - 每行固定带 request ID 列，原来的 `[request_id=…]` 改为 `[…]`，不属于任何请求的行是 `[-]`。
  - 消息从各写各的句子改为“事件名 + 字段”，例如 `send.done transport=WS action=send_group_msg target_id=123456 message_length=42`。
  - logger 名改为模块名：插件原来经 `context.logger` 记在 `plugin.<插件名>` 下，现在是 `plugins.<插件名>.<模块>`。
  - 常用的旧串：`xiaoqing_chat step=<步骤>` 现在直接以步骤名开头（步骤名没变），原因字段 `reason=` 改为 `reason_code=`；聊天重置审计 `reset_audit` 改为 `session.reset`；`xiaoqing_life step=<步骤>` 改为 `decision`、`session`、`wind_down`、`research.round`、`source.failed`、`daily_summary` 等事件，`daily_summary` 的计数在 `counts.<项>` 下；`xiaoqing_agent model call` 改为 `model.call`，耗时键是 `elapsed_s`。
  - 确认重启时找的“日志系统初始化完成”还在，原来的几行合成一行 `日志系统初始化完成 level=… dir=… keep_days=…`。
- **发送成功的日志不再带正文预览；标识明文，正文只记长度和指纹**：OneBot 发送成功原来记一段截短、打码的消息预览（5.3.1 起敏感私聊记 `[sensitive]`），现在一律是 `send.done`，只记 `message_length`。整个日志按同一套规则记录：QQ 号、群号、`chat_id`、`message_id` 明文（xiaoqing_chat 原来把它们脱敏）；消息正文、回复、提示词、命令、路径、URL、主机名、昵称只记长度和指纹，例如 `<17ch #5948c5c6>`，指纹在同一进程里稳定、重启后更换；凭据键下的值脱敏；数字、日期照写；异常记类型名、位置（`error.at`）、异常链最里层的类型（`error.cause`）和状态码一类的属性（`error.status`、`error.errno` 等），不记异常消息，同样的摘要可以用 `core.shared.log.summarize_exception()` 取到。
- **Pendo Web 的 uvicorn 日志进主日志**：原来 uvicorn 按自带的日志配置直接写到标准输出和标准错误，`logs/xiaoqing.log` 里看不到；现在它不再自己配置日志，WARNING 及以上的记录按统一格式写进主日志。
- **定时任务每次运行带 request ID**：每次运行生成一个 8 位 ID，这次运行的日志和插件拿到的 `context.request_id` 都是它；原来定时任务里的日志没有 request ID。

### 改进与修复

- **插件日志的文件名和行号指向调用处**：原来经 `context.logger` 记的行，文件里的 `(文件名:行号)` 一律是 `context.py` 里转发的那一行；现在是插件里写日志的位置。
- **`.log()` 这类调用不再丢 request ID**：原来 `context.logger` 只给 `debug`、`info`、`warning`、`error`、`exception` 补 request ID，`log()`、`critical()` 等其他方法直接转给底层 logger，记下的行没有 ID。现在 request ID 由日志系统按当前作用域补上，和调用方式无关。
- **同一条消息的 Core 行和插件行带同一个 ID**：原来 Core 把 request ID 手写在消息开头（`[…] Received: …`），ID 列是 `-`，只有插件行的 ID 列有值。现在 ID 在消息进入时生成，从收到、解析、插件处理到回复发送（`send.start`、`send.done`）和回执结算，Core 和插件的每一行都在 ID 列带同一个 ID，消息里不再重复。三条入口各自生成：主动 WebSocket 在客户端收到事件时，`ws.event.received`（Action 的响应帧不记这一行）、处理器的日志、回复发送和处理失败的 `ws.handler.failed` / `ws.handler.fatal` 都带它，队列满时丢掉最旧事件的 `ws.queue.full` 记在被丢那个事件的 ID 下；入站 HTTP 按请求，响应写完、回执结算完之前都在这个 ID 下，访问记录 `inbound.http.access` 也带它；入站 WebSocket 每帧一个，随事件交给处理它的 worker。没能发出的入站结果（处理被取消后才返回、被别的请求丢弃、遇上停机）在它自己的 ID 下回滚回执。入站调度的 worker 和主动 WebSocket 按发送者排队的 drainer 依次处理多个事件，自己不带 ID。经 agent 代为执行的命令带 `<原 ID>.command.<操作 ID>`，没给操作 ID 时是 8 位十六进制（原来是 12 位）。插件的加载、初始化、卸载和关闭在没有 ID 的作用域里运行，`/reload` 时插件启动的后台任务不会继承这条命令的 ID；Codex 的任务 worker 和 Jupyter 的空闲监控也不再沿用启动它们的那条请求的 ID，Codex 的每个任务按发起它的请求 ID 记。
- **未知命令不再整串记录**：原来 `Unknown command: '…'` 记下用户打的整个命令词；现在 `command.unknown` 只记截断后命令词的长度和指纹。
- **日志里的换行会被转义，长消息会被截断**：原来消息里的换行会让一条记录占好几行，外部文本能借此伪造看起来独立的日志行；现在换行和控制字符转义成 `\n`、`\r`、`\xNN`，超过 4000 个字符的消息截断并注明多出的字符数。
- **异常回溯不再带异常消息**：原来 `logger.exception()` 和带 `exc_info` 的记录在行后附上标准回溯，异常消息原样写出，里面的正文、路径或凭据都会落盘，文件路径带着本机目录，换行和长度也不受上面的限制。现在异常链上每个异常一段，每段最多留最里面的 48 帧，写成 `文件:行 in 函数`（项目内、第三方包内或标准库内的相对路径），省掉外层帧时注明 `…(+N earlier frames)`；段末的类型行带状态码一类的属性，例如 `core.sdk.ai.AIRequestError (status=504)`；整段不超过 8000 个字符。别的 handler 已缓存在记录上的标准回溯也会重新渲染。
- **第三方库日志的参数按字段规则写出**：原来库的日志按库自己拼好的样子写出，参数里的 URL、请求头、对端地址和报文原样落盘。现在行里保留库代码里的消息模板，参数按 `LogEvent` 的字段规则换掉再填进去：数字和日期原样，异常写类型名，容器写 `[N items]`，文本和其他对象只记长度和指纹（位置参数没有键名，看起来像标识的文本也不例外），例如 `apscheduler.scheduler: Execution of job "<45ch #25c1a32c>" skipped: maximum number of running instances reached (1)`。参数填不进模板时写模板加 ` <arguments do not match the format>`；库自己拼好、不带参数的消息照原样写。
- **入站 HTTP 的访问记录只留方法、状态码、路由和耗时**：原来由 aiohttp 自带的访问日志每个请求记一行 INFO，带对端地址、完整请求行（含查询串）、Referer 和 User-Agent。现在入站监听器在 `core.channels.onebot.server` 上记 `inbound.http.access`：`method`（非标准方法写 `OTHER`）、`status`、命中的路由模板 `route`（没有命中时省略）和 `elapsed_s`；状态码小于 400 记 DEBUG，400 及以上记 WARNING；`POST /event` 这一行带该事件的 request ID，其他路由是 `-`。aiohttp 的 `aiohttp.access` 行不再写。
- **未捕获的异常记成事件**：原来主线程、其他线程里没捕获的异常和析构时忽略的异常由解释器打印到标准错误，带异常消息和标准回溯，不进日志文件；事件循环里没人处理的异常由 asyncio 的默认处理器记一条消息，拼进 `repr(task)` 和异常消息。现在分别记成 `core.shared.log` 上的 `process.uncaught`（CRITICAL）、`thread.uncaught thread=…`、`process.unraisable` 和 `asyncio` logger 上的 `asyncio.unhandled kind=… task=…`，`kind` 是 `task_exception`、`future_exception`、`callback_exception`、`pending_task_destroyed`、`unclosed_resource` 或 `other`，都附上面的回溯；进程入口以异常结束时记 `process.failed`，退出码 1。进程入口在读配置之前就装好只写控制台的日志，这段时间里的记录也是同样的格式。
- **日志写不出去时只写一行诊断，午夜轮转被挡住时不再丢日志**：原来出口写不出去时，标准库在标准错误打印 `--- Logging error ---`、回溯和这条记录的消息与参数，每条记录一次；Windows 上午夜轮转遇到文件被别的进程打开着，那条记录丢掉，之后每条记录都再试轮转、再丢掉，直到文件被放开。现在在标准错误写一行 `log.output_failed handler=console|file stage=write|rollover error=…`，同一出口同一阶段第一次立即写，之后每分钟最多一行并带上压下的次数 `suppressed`；轮转失败时记录照常写进当前文件，下一条记录再试轮转。
- **`console`、`file` 都关时不再往标准错误输出**：原来两个出口都关后根 logger 没有 handler，WARNING 及以上由标准库的兜底 handler 写到标准错误，不带统一格式和 request ID；现在读到配置之后不输出任何日志。
- **OneBot 重连连续失败只在第一次记 WARNING**：原来主动 WebSocket 每次重连失败都记一条 WARNING，连不上时日志里全是这一行；现在连续失败的第一次是 WARNING，之后降到 DEBUG，重连成功时 INFO 级的 `ws.connected` 带上这期间的失败次数 `failures`。
- **发送被拒不再记两行**：OneBot HTTP 拒绝或没确认一条 Action 时，传输层已经带 retcode 记过一次，投递层又记一行 `Action was rejected or not acknowledged by OneBot HTTP`；去掉后一行。
- **插件不再各带一套日志工具**：xiaoqing_chat 的 `logging_utils.py`（`log_step` 和几个脱敏函数）删除，耗时累计移到 `timing.py`；媒体模块的 `media_log` 删除；写死的 logger 名（`plugin.xiaoqing_chat`、`pendo.web`、`plugins.xiaoqing_memory`）改为模块名。

## 5.3.1 — 2026-11-16

### 升级须知

- **装成包以后，`xiaoqing` 命令在运行目录里找配置**：原来入口总把 `main.py` 所在的目录当根目录，wheel 安装后那是 site-packages，配置找不到，数据和日志也会写进安装目录。现在配置读运行目录下的 `config/`，数据和日志写到它下面的 `data/`、`logs/`；运行目录用 `--root` 指定，不指定时源码目录里运行是源码目录（和原来一样），装成包以后是当前目录。插件代码总从 `plugins` 包的安装位置加载。
- **arXiv 推理命令行改到插件里**：`python scripts/arxiv_inference_cli.py` 改为 `python -m plugins.arxiv_filter.inference`，参数不变。
- **几个脚本换了位置，用法跟着换**：隐私检查改为 `python .githooks/check_private.py [--all]`（pre-commit 钩子照常调用，钩子路径不变）；重复代码检查并入工具测试；`run_xiaoqing_life_session.py`、`run_xiaoqing_memory_consolidate.py` 改为 `python -m scripts.chat_eval life …`、`python -m scripts.chat_eval consolidate …`，参数不变。
- **全量 UAT 不再改写 `config/config.json`，`--recover` 去掉了**：见下面“脚本整理”。
- **测试依赖 `aioresponses` 的下限提高到 0.7.9**：0.7.8 在 aiohttp 3.14.5、yarl 1.25.1 下会把查询参数重复编码，xiaoai 的 6 条测试失败。已有开发环境里装着旧版本的，重新安装一次依赖。
- **同步脚本先比对定时任务的推送目标**：部署配置漏写某个定时任务的目标群时，任务不会停，而是改投 manifest 或 `default_group_ids` 里的群；原来同步前只检查文件在不在、摘要对不对，看不出推送范围变了。现在 `scripts/sync_to_remote.sh` 同步前经 ssh 只读取回部署机上的 `config/config.json` 和各插件的 `plugin.json`，和本机要同步过去的同一组文件分别算出每个会运行、会投递的定时任务发往哪些群，逐个比对（`scripts/check_schedule_targets.py`，与调度器用同一个目标群解析函数）。预览时列出变化；`--apply` 遇到变化就拒绝同步，确认是有意改动再加 `--accept-target-changes`。本机要能运行 Python（默认 `python`，可用 `PYTHON_BIN` 指定），部署机只需要 `sh`。
- **改监听地址的 `/reload` 失败后的行为变了**：新监听器起不来时，旧监听器在原地址继续收消息，只认当前发布的 token（原来入站监听会断）。见下面“修复”。
- **直接使用 Core 类的代码要改**（插件拿到的上下文不受影响）：`XiaoQingApp` 只接受根目录和可选的插件目录；`Dispatcher` 的 `semaphore` 必须是 `AdjustableSemaphore`，去掉了 `clock`、`random_gen` 参数；`core.shared.constants` 去掉了 `IClock`、`IRandom`、`SystemClock`、`SystemRandom`；直接构造的 `PluginContext` 要传 `settings_reader`、`secret_reader`，否则读设置和凭据时报错；`InboundServer` 在 `start()` 之后才接纳事件；`core.runtime.plugin_manager` 只导出 `PluginManager`，其他名字从 管理器辅助模块 导入。

### 修复

- **登录 Code、二维码提示不再写进日志**：Pendo 登录 Code、xiaoai 登录提示这类敏感私聊，发送时 Core 先去掉了敏感标记，OneBot 发送成功后的日志照常写消息预览；Code 比预览上限短，会完整落盘，没用过、没过期的 Code 能拿去换登录会话。现在敏感标记一直带到 OneBot 传输，日志里只写 `[sensitive]`，序列化上线时去掉标记；入站 WebSocket 广播收到的副本不带标记。
- **`bot_name` 填错不再弄坏之后的消息处理**：配置校验原来不管 `bot_name` 的类型，填成数字、数组也能通过；重载后消息解析器先换了缓存、再编译名字匹配规则，编译失败时错误的值已经留在缓存里，下一条消息解析就报错。现在 `bot_name` 必须是字符串，不是就拒绝这次重载、保留原配置；解析器也改为匹配规则编译成功后才换缓存。
- **`/agent result` 补发时，附件结果不明不再记成已送达**：原来文字一确认发出就记 `sent`，附件只看明确的失败，结果不明的附件被忽略。现在和当轮交付同一条规则：文字和每个附件各有一个结果，任一部分没发出记 `failed`，全部确认才记 `sent`，其余记 `unknown`；上传过程中出错时，各附件按结果不明计。
- **`/agent new` 之后，之前开始的任务不再把旧会话写回来**：清空原来只是删掉会话文件。清空前就在跑的任务结束时，发现文件不在或会话 ID 不同，就用任务开始时读到的记录写回：旧会话重新出现，或者覆盖清空后新开、已经保存的会话。会话过期、被另一个任务的新会话取代时也一样。现在会话文件带修订号，每次写入加一；清空改为写入修订号更大的“已清空”标记，新开会话时记下当时的修订号。任务结束写回时，还是同一个会话就接在后面；修订号没变（这期间没人写过）就按开始时的记录写；否则这一轮不写回会话，任务记录照常保留。旧的会话文件没有修订号，按 0 读取。
- **目标都失效时，规划器能清空目标**：目标分析模型答 `[]` 时，JSON 解析返回“解析失败”，“模型明确答空数组就清空目标”的分支永远走不到，失效的目标一直留着。现在字面上是空数组就返回空列表。处理器里“推不出目标就清空目标”的分支同样走不到，一并删掉。
- **对方只发表情时，她只回一个表情不再被拒**：本地审查把她要发的 `[想发表情:…]` 标记里的“表情”二字当成在谈论媒体形式，拒掉后重新生成，最后落到兜底句“等我一下，脑子突然卡壳了”。现在判断前先去掉她要发的媒体标记；围着图片、表情本身打转的回复照旧拒绝。
- **主动开口认得出这个群聊过的更多话题**：统一记忆给主动开口返回这个群还记着的话题词（最多 20 个），网上生活也按最多 20 个接收，聊天插件在中间解析时却只留前 3 个，大多数“这个群聊到过”的事认不出来。去掉了中间这一层上限；回复时记忆本来就只给 3 个，回复不受影响。
- **改监听地址的 `/reload` 失败后，入站不再断**：`/reload` 改监听地址时，不再被声明的旧监听器的凭据在发布那一刻收回。新监听器起不来（例如新端口被占用）后，原来的回退去重启这个已经没有凭据的旧监听器，必然失败，报出来的是“重启失败”，掩盖了真正的绑定错误，之后 Bot 没有入站监听；新旧端口不重叠时，旧监听器还绑着端口，却拒绝所有请求。现在旧监听器在原地址顶替新声明的监听器，带着当前发布的凭据继续收消息（发布前的凭据不再有效，当前没有可信凭据时不接纳）；配置应用报出绑定失败本身，并记一条错误日志。之后再 `/reload` 会重试切换，监听配置再变就照常收回它的凭据。`/reload` 的回复在后台应用配置之前就发出，这个失败只记在日志里。
- **入站服务器停止时主动关掉还连着的 WebSocket 客户端**：空闲的连接停在读消息上，不会自己发现服务器在停止，停止要等到 aiohttp 的关闭超时（60 秒）才返回。现在排空在途处理、等 worker 把已经拿到的结果发完之后，逐个以 1001（going away）关闭，每条连接的关闭都有界。
- **停止时不再执行 WebSocket 队列里还没开始的事件**：WebSocket 事件收到时就登记进分发器，排队的只是等着把结果发回去的那一步；停止时这些事件的结果原本就会被丢掉，可分发器在排空期间仍会把它们执行一遍（有副作用，结果白算）。现在停止一开始就撤掉队列里还没有 worker 接手的事件。HTTP 上报方断开连接时不取消对应的事件，这是有意的：标准 OneBot 上报的回复经 action API 发出，NapCat 等超时断开时这条消息照样要处理。
- **去掉走不到的分支**：`ReplyRejected` 去掉恒为真的 `need_replan`（被拒就表示要重新规划）；Pendo 改条目时“存储的条目类型不受支持”、改设置时“更新失败”两处返回 500 的分支走不到，去掉，`update_user_settings` 不再返回值。

### 脚本整理

- **全量 UAT 用独立的运行目录**：原来 UAT 为了隔离，临时改写仓库里的 `config/config.json`，为此带着备份、恢复锁、逐字节恢复和 `--recover`。现在按本机配置在报告目录 `runtime/config/` 写一份测试配置和密钥副本，用 `main.py --root <报告目录>/runtime` 启动，仓库里的 `config/` 不动，结束时删掉密钥副本；报告里“config 逐字节恢复”改为“config 未改动”。备份、锁、`--recover` 和原子写文件等配套代码一并删掉（`run_full_uat.py` 1444 → 1155 行）。
- **去掉 UAT 里隐藏旧插件数据目录的逻辑**：它是为 Core 把 `plugins/<name>/data/` 搬到数据根目录的迁移准备的，这个迁移 5.3.0 已经去掉；留着反而会把插件里真叫 `data` 的源码目录临时挪走。
- **chat_eval 端到端驱动同样用 `--root` 启动**：不再在子进程里替换 `ConfigManager` 来换配置文件，测试配置和密钥副本放在本次输出目录的 `runtime/config/` 下。
- **arXiv 推理命令行并进插件**：`scripts/arxiv_inference_cli.py` 移到 `plugins/arxiv_filter/inference/__main__.py`，和插件的训练工具放在一起；在包里不再需要改 `sys.path`。
- **检查脚本移出 `scripts/`**：`check_private.py` 是 pre-commit 钩子的实现，移到 `.githooks/`；`check_installed_wheel.py` 只有 CI 用，移到 `.github/`；`check_redundancy.py` 本来就随测试跑，代码并进 `tests/tooling/`，不再单独留一个脚本。`check_schedule_targets.py` 是 `sync_to_remote.sh` 同步前的推送群比对，留在 `scripts/`。
- **两个插件真实验证脚本并进 chat_eval**：`run_xiaoqing_life_session.py` 和 `run_xiaoqing_memory_consolidate.py` 合成 `scripts/chat_eval/plugin_runs.py`，作为 `life`、`consolidate` 子命令；读本机配置共用一个函数。顺带修掉 chat_eval 里原有的 3 处类型标注错误。
- 整理后 `scripts/` 顶层是 `chat_eval/`（真实模型评测与验证）、`run_full_uat.py` + `run_command_matrix.py` + `run_core_pressure.py`（全量 UAT，后两个也能单独对运行中的服务使用）、`sync_to_remote.sh` + `check_schedule_targets.py`（同步到生产）、`format_code.py`，以及 Windows 启动的四个文件（双击启动、双击停服、PowerShell 看护、日志轮转泵，各管一层）：从 19 个文件减到 10 个文件加一个 `chat_eval/` 目录。

### Core 去掉只为测试存在的代码

- **插件管理**：加载只走带加载事务的路径，去掉没有事务的私有加载入口和它用的临时源码查找器；已加载插件的 `mtime` 只会是内容指纹、执行门必有，去掉了对数字 `mtime`、缺执行门的处理；恢复旧一代总带源码快照，去掉了无快照恢复和为它留的父链例外；发布没有入口授权的插件改为报错（原来当作“内存中合成的插件”跳过静默导入）。
- **应用和分发器**：`XiaoQingApp` 不再接受注入的配置管理器、路由、插件管理器、分发器、调度器和会话管理器；分发器的并发限制器必有，时钟和随机源接口去掉，直接用 `time`、`random`。
- **插件上下文**：设置和凭据只经 Core 给的读取器，不再从构造时传入的字段回退。
- **入站服务器**：构造后不接纳事件，`start()` 之后才接纳；HTTP 回复总在 aiohttp 的写边界上发送，原来为测试里的请求替身跳过。
- **执行门必有之后**：去掉卸载时补建执行门的分支、服务调用里的空门判断、登记新一代时另造已加载对象的回退，以及为“内存中合成的插件”保留的数据目录回退；定时任务执行时总带着已加载的插件对象，去掉了按插件名去找、找不到就不经执行门直接跑的回退；WebSocket 处理函数里多余的启用判断（路由只在启用 WebSocket 时注册）也去掉。
- **其余**：OneBot 客户端的重连等待和抖动直接用 `asyncio.sleep`、`random.random`，去掉了可替换的实例属性；调度器去掉为测试换类留的 `AsyncIOScheduler` 别名；替换根 logger 的 handler 时一律关闭，不再给 pytest 的捕获 handler 留例外；去掉只有测试读的 `worker_thread_count` 和 `core.runtime.plugin_manager` 对其他模块名字的再导出。
- 相应的测试改为经真实插件目录加载插件（插件源码经 `tests/helpers/plugin_manager_test_support.py` 把观察结果交回测试）、真实启动入站服务器发真实请求、真实的 APScheduler、在标准库边界上替换时间和随机；只在测已删接缝本身的测试删掉。

### 测试只覆盖当前功能

全部测试逐个读了两遍，规则写进了插件开发手册的“验证与文档”一节：用例从公开入口进入，替身只放在边界上，不断言产品自己的固定文字，共用辅助放在 `tests/helpers/`。

- **第一遍：删掉只为某次修复写的测试和重复的测试**，按“测试覆盖当前功能的行为契约”整理：
  - 删掉三类测试：与另一条保留的测试走同一路径、断言同一件事的；断言旧代码、旧字段或旧导出已经不存在的；只断言源码写法的，包括常量取值、提示词和样式表里的原话、内部函数的调用次数、构造参数原样读回。
  - 同一流程只换输入的测试，合并成参数化；名字和说明改成描述现在的行为。
  - 几处只写成恒真形式的断言，收紧为确定的期望值；一条没有任何断言的 jupyter 测试补上了结果断言。新增一条测试，覆盖当前这一轮消息里图片、表情包、QQ 表情标记的拆分。
  - 测试节点从 8084 个减到 7913 个，覆盖率不变（81.93%）。清理前后逐行对照，不再被测试执行的只有 3 行：earthquake 里只创建 `requests.Session()` 的一行工厂函数，以及入站服务器在没有事件循环时跳过鉴权轮换的提前返回。
- **第二遍：不再替换产品自己的函数，不再断言固定文字**：
  - 原来把插件或 Core 的内部函数、常量、模块状态换成替身的测试，改成从命令、服务、定时任务和模块的公开函数进入：喂真实输入，在真实的数据目录和数据库里布置状态，在边界上制造失败（网络请求抛错、SQLite 触发器拒绝写入、`os.replace` 对某个文件失败、子进程起不来）。xiaoqing_chat 的模型换成按调用种类回答的剧本模型，走真实的模型网关。按分类脚本统计，替换产品代码里名字的 patch 从 2023 处减到 514 处；剩下的是产品模块里对外部出口的引用（网络请求、模型网关、子进程、时钟、随机数、平台判断），以及只能这样写的几类：把并发停在某个确切位置、放行后照常调用原函数的屏障，在真实输入走不到的确切位置注入的失败，模块级锁、缓存和后台任务句柄的重置，换成临时目录的文件位置常量，调短的超时和轮询间隔，要喂很大的数据才碰得到的上限，可选依赖是否可用的标志。每一处保留都逐条核对过原因。
  - 删掉对产品固定文字的断言：提示词、人设卡、帮助文字、日志格式串里不随输入变化的原话。测试自己喂进去的文字（泄漏探针、用户输入的标题）照常断言；只在某个条件下才拼进去的段落，按条件断言它在或不在。
  - 改写时找到的产品问题见上面“修复”。另外去掉了几处只为测试替身存在、或任何真实情况都走不到的写法：xiaoqing_life 读人设事实时的 `except`（读卡失败在上一步已经处理）；OneBot 连接尝试结果里给测试替身留的“只返回秒数”一支；qingpet 对没有 logger 的上下文的退路；arxiv_filter 安排 Codex 摘要时对没有 `send_action`、没有 `state` 的上下文的退路。
  - 改写时按文件做过打坏检查：在内存里把被测的产品函数换成空操作或固定返回值，改写后的测试应当失败（少数做不到的逐条说明了原因）。收尾时又对 Core 和 13 个插件抽查了 15 项，每一项都有测试失败。
  - 两条回复延迟测试原来按“目标等待 ± 0.2 秒”断言，机器忙时这一轮自己花掉的真实时间超过 0.2 秒就会失败；改为按这一轮实际花掉的时间给出上下界。新增一条测试：今天的生活小事还没安排时，聊天这一轮在后台安排一次，第二轮不再安排（原来的测试把这一步整个替换掉了）。
  - 第二遍开始时测试节点是 7919 个（第一遍之后先试做的目标清空、入站监听切换两组改写把 6 个节点换成了 12 个），加上 Core 去掉只为测试存在的代码后的改写，结束时 7968 个；覆盖率（`core`、`plugins`、`scripts`）从 82.07% 到 82.96%。按内容对齐后逐行对照：改写中不再被走到的行为都从公开入口补回了测试，例如在忙时主动开口只有一半概率抽空、私聊主动开口带上她的自我页和近况、改日程时模型直接给出的提醒时刻、要接的那句被刷屏挤出记录时丢弃回复、qingssh 读本机 known_hosts 和连接数上限的回退、插件旧一代没有 `init` 或 `init()` 不收上下文时的恢复、命令入口最外层的脱敏兜底。仍不再被执行的产品代码有 70 多行（另有 240 多行随代码一起删掉），都是兜底和竞态防线：xiaoqing_chat 里记录失败时只写调试日志、整轮失败时回脱敏错误的兜底；依赖随机数的分支（qingpet、回复延迟抖动）；回复和文字分段的防御性回退；入站服务器排空超时、停止时取消排队票据和“关闭中拒绝”的几处（真实请求在监听关掉后连不上，走不到这里）；插件热重载期间授权或路径变化的复核失败、别的管理器占着命名空间时的清理路径。
- **测试辅助**：
  - 多个测试文件共用的替身和辅助都在 `tests/helpers/`，测试文件之间不互相导入。几个文件各写一份的同一个替身合成一份：pendo 的冻结时钟、SQL 语句记录和拒绝插入的触发器，Core 的命令登记，jupyter 内核、qingssh 流式通道、WebSocket 连接、微博、米家云端地址的替身，`os.replace` 按文件名失败，qingpet 让某张表更新失败的触发器，xiaoqing_life 的人设卡文件。
  - xiaoqing_life、xiaoqing_memory、arxiv_filter 的测试支撑从插件测试目录或测试文件里移到 `tests/helpers/`；从真实 `plugin.json` 构建完整命令目录的辅助在 `tests/helpers/plugin_manager_test_support.py`。
  - helpers 里被别的文件导入的名字都是公开名；测试要直接调用产品的私有函数时从产品模块导入，不再经 helpers 转手。没人导入的再导出和辅助去掉。
  - qingpet 的测试用 conftest 里的两个 fixture：`qingpet_db` 直接测服务和数据库，`qingpet_runtime` 经插件自己的 `init` 打开真实数据库。两个 jupyter 测试共用 `tests/helpers/http.py::valid_png`。
- 测试位置与文件名：
  - `core.sdk.ai` 的传输重试测试移到 `tests/core/test_ai.py`。
  - 三个文件按内容改名：`test_xiaoqing_chat_llm_gateway.py`、`test_xiaoqing_chat_memory_db.py`、`test_research_direction.py`。
- `tests/ci_skip_allowlist.toml` 的条目都与现有测试对应：
  - 两条改成拆分后的测试名；
  - 两条 WebP 条目的匹配模式改为能真正匹配参数化 ID；
  - 删掉一条已不存在的测试。

## 5.3.0 — 2026-11-15

### 升级须知

#### 升级时必须做的事

- **依赖**：`aiohttp` 的下限提到 3.14.4（原来限制在 3.14 以下，装到的 3.13.x 有 22 个已公开的漏洞，包括 HTTP 解析器和 WebSocket 内存耗尽）。升级后在运行环境里执行一次 `pip install -r requirements.txt`。
- 升级前在部署机上备份 `data/xiaoqing_chat/`。旧数据第一次推送时自动导入统一记忆，旧文件只读不改：`vdb/` 里的人物事实和话题摘要、`person_profiles/`、`life/self_timeline.json`、`life/open_loops/` 和已经不再使用的 `thinking_back/`、`fact_extraction/`、`hippo_memorizer/`（话题摘要）原样留在磁盘上，下一个版本删除；重置会话时照旧删掉这个会话的这些文件。
- 新增插件 xiaoqing_memory（小青的统一记忆），默认开启。给它配置 `config.plugins.xiaoqing_memory.ai.routes.reasoning` 后才做夜间整理；不配置时照常记录和取用，只是不整理。发行示例配置已加上这一块（`gpt-terra` 为主模型），本地的 `config/config.json` 需要同样加上。
- **只属于这个部署的设置都改到 `config/config.json`**，仓库里的其他文件在部署目录里与发布版本一致：同步脚本去掉了保留清单，部署目录里的 `plugin.json` 不再保留、会被仓库版本覆盖。
- 定时任务的目标群：原来写在部署目录 `plugin.json` 里的目标群移到 `config.plugins.<插件名>.schedules.<任务 ID>.group_ids`：小青主动开口是 `plugins.xiaoqing_chat.schedules` 下的 `xiaoqing_chat.proactive`，地震是 `plugins.earthquake.schedules.poll`。同步脚本会把本机的 `config/config.json` 推上去，同步前确认本机这份已经写好这两项：没写的话这两个任务不会停，而是回到 `default_group_ids`，发往的群可能变多。
- Minecraft 服务器地址移到 `config.plugins.minecraft.servers.<配置名>`（字段不变），RCON 密码仍在 `secrets.plugins.minecraft.<配置名>`。Minecraft 插件目录下旧的 `config.json` 不再读取，升级前先把里面的服务器写进部署配置；同步脚本和忽略规则里为这个旧文件留的排除项也去掉了，部署目录里残留的这个旧文件会在下一次同步时删除。

#### 配置和数据格式的变化

- `config.plugins.xiaoqing_chat` 下的字段现在盖过行为文件 `xiaoqing_config.json` 里的同名字段（原来是行为文件优先）。只在这里写了 `ai` 路由的部署不受影响。
- xiaoqing_chat 行为配置的 `memory` 一节只剩 `enable_memory_retrieval`、`conversation_idle_gap_seconds`、`top_k`、`min_score`；`life.self_timeline_max_entries`、`life.open_loop_max_per_chat` 去掉了（上限和保留期由统一记忆管），`summarizer` 一节（话题摘要）和 `memory_db_save_debounce_seconds` 也去掉了；`expression.max_injected` 和 `reflection.max_avoid_patterns` 也去掉了（都不起作用）。旧字段写在配置里会被忽略，部署配置里还留着这些键也不会报错。
- `command_prefixes` 现在由配置层校验：写了就必须是非空列表、每项非空（不写时是 `["/"]`）。空列表（带前缀的命令全部失效）和含空串的列表（每条消息都算命令）原来能加载，现在启动和 `/reload` 时按配置无效拒绝。
- xiaoqing_chat 的行为文件只读 `plugins/xiaoqing_chat/config/xiaoqing_config.json`，不再回退到插件根目录下的同名文件。
- 这些旧写法和旧数据格式不再读取：codex 顶层平铺写的 `arxiv_summary_label` / `arxiv_summary_cwd` / `arxiv_summary_methodology`（现在写在 `arxiv_summary` 一节下的 `label` / `cwd` / `methodology`）；黑话库的 `is_global` 标记；表情库索引的单值 `source_chat_id`；表达反思队列“每个会话一个字典”的格式。
- 一次性迁移代码去掉了：jupyter 对旧 `figures` 目录的清理；xiaoqing_life 的一次性数据修复（5.2.0 启动时已经执行过）。
- arxiv_filter：没配 `model.path`、也没设 `ARXIV_MODEL_PATH` 时只回退到 `best_model/`，不再自动去找 `best_model_interest`、`best_model_knn`、`best_model_title`。随仓库的配置写了 `model.path`，不受影响。
- Pendo 看板接口 `/api/dashboard` 的 `summary.diary_month` 改名为 `summary.diary_recent`（它数的一直是近 30 天的篇数）；自带的网页已同步，自己写了客户端读这个字段的要跟着改。
- 这两处旧兼容去掉了：Pendo 网页接口的旧路径 `/diary/templates`（现在只有 `/config/diary/templates`）；Core 把 `plugins/<name>/data/` 搬到数据根目录的迁移（插件的数据只在 `data_root/<插件名>/` 下，插件目录里名叫 `data` 的目录只是普通源码目录）。同步脚本和忽略规则里为这两处留的排除项一并去掉。

#### 写插件的人要改的

- `PluginManager.load_all()` 改为协程（`await plugin_manager.load_all()`），`load_plugin()` 和 `wait_inits()` 去掉。
- `CommandSpec` 去掉 `admin_only`、`help_text` 和 `usage`，必须带命令声明，用 `CommandSpec.from_manifest(插件名, 命令声明, handler)` 构造；`plugin.json` 的写法没有变化。
- `InboundServer` 必须传入 `event_dispatcher`。
- `PluginContext.config_manager` 和 `core.sdk.interfaces.ConfigManagerLike` 删除（这个字段原来恒为 `None`）。
- 没有 `handle_session` 的插件不再在会话续接时被以 `handle("__session__", …)` 的形式调用。
- `ws_queue_size` 在每一层都是正整数：入站服务器和 OneBot 客户端不再各自解释 0（配置层本来就要求 1 到 10000，0 只可能来自直接构造；`OneBotWsClient(queue_size=0)` 现在报错）。
- 完整 UAT 改为直接运行 `python scripts/run_full_uat.py`，`scripts/run_full_uat.sh` 去掉了；参数不变。报告里 WebSocket 矩阵阶段的名字改为 `ws-matrix`（与 `--phases` 的取值一致），报告 JSON 去掉 `environment_policy`、`python_version_gate`、`version_gate` 三个常量字段。

#### 不用操作但行为变了

- xiaoqing_chat 的 `plugin.json` 有两处变化：`uses_services` 加了 `memory.record`、`memory.recall`、`memory.search`、`memory.forget`，`schedule` 加了 `xiaoqing_chat.memory_sync`（每小时 13、43 分）。xiaoqing_agent 和 xiaoqing_life 的 `plugin.json` 也加了 `uses_services`。这些文件随同步原样更新（同步脚本不再保留部署目录里的 `plugin.json`，见上面“升级时必须做的事”）。
- qingpet 的表结构升到第 7 版：去掉只写不读的 `schema_migrations` 表（版本只记在 `PRAGMA user_version`）和与主键列完全相同的索引 `idx_daily_likes`。第一次启动时自动升级，升级前照例留一份 `qingpet.db.pre-migration-v6.bak`。送礼和小游戏的冷却改记在 `action_quotas` 表里，升级当天已经用掉的送礼次数和进行中的冷却会重新算一次；`minigame_cooldowns` 表和 `group_configs.natural_trigger_enabled` 列不再读写，旧数据库里留着不影响运行。
- 只喊名字（正文只有“小青”，或只 `@` 她、没带图）回到预设短应答：Core 对所有闲聊插件都调用 `call_bot_name_only`，不再把小青的这类消息交给 `handle_smalltalk`。xiaoqing_chat 行为配置新增 `bot_name_only_replies`（默认 12 句），随行为文件同步。
- 新增提交前检查，想用才需要做：克隆后执行一次 `git config core.hooksPath .githooks` 启用。不想公开的词（群友昵称、单位名等）一行一个写进 `config/private_terms.txt`，这个文件不进 Git 和 Docker 构建。`scripts/check_private.py` 的用户目录检查同时匹配反斜杠写法（`C:\Users\<名>`）和 `/home/<名>`，提交里带这类路径会被拦下。

### 变化

#### 统一记忆

- 统一记忆：xiaoqing_chat、xiaoqing_agent、xiaoqing_life 原来各记各的——聊天只留最近 200 条原文，上面的话题摘要却永久保留、只增不删（部署快照里一个群 163 条，27 条标题和更早的近似重复）；人物资料又少又重复（9 个月 6 份、54 条事实，一个人 22 条里三件事各重复 4 条）；agent 没有跨会话记忆，也看不到聊天侧对这个人的了解；“她自己的生活”有三个来源，隐私范围在三处各自实现。现在收成一个插件：
  - **四层**：只追加的原始记录（事件，按范围按月 JSONL，保留 365 天）→ 带范围、来源和逐字摘录的笔记 → 关于每个人、每个群和她自己的页面（每行引用笔记，人物页 ≤600 字、群页和自我页 ≤800 字）→ 每轮按预算取出的几行。设计见 [记忆插件架构文档](plugins/xiaoqing_memory/ARCHITECTURE.md)。
  - **范围**：`global`、`g<群号>`、`u<QQ号>`，可见性只有一个函数：私聊的事不进群，一个群的事不进另一个群，他在群里说过的自己的事可以带进和他本人的私聊。Core 新增四条服务契约（`memory.record` / `recall` / `search` / `forget`）和 `MemoryService`，把调用方名字、主体类型和用户主体所在的会话写进载荷，调用方不能自己声明；各调用方能写的类型固定。来源链里有网页文字的内容不会交给有命令执行能力的 agent。
  - **夜间整理**：每 30 分钟检查一次，夜间窗口（02:00–05:00）或积压 150 条时整理：从原始记录写笔记（摘录必须出现在被引用的那条原文里，关于某人的事必须出自他本人的话或替他办的事，同一件事只更新印证时间，住址工作这类改口时替换旧说法）→ 并页面（引用不对或超字数时整页作废，没有预算时新笔记确定性追加到“最近”）→ 每晚抽几行对照原文核对（不支持的删掉并撤回笔记）→ 清理。每天模型调用上限 16 次，先占后用。提示词只写记忆是干什么用的、每个小节放什么，不写禁用清单。
  - **xiaoqing_chat**：消息落盘后推给统一记忆（推过的键记在 `memory_outbox.json`，失败时下次补推，`memory_sync` 定时补推）；每轮回复前一次 `memory.recall`，纯内存、不调模型，取说话人页面、群页、与这句话相关的旧事（含还没整理的原始记录、话里点名的群友的页面；迁移来的旧话题摘要只在对方明确回指以前的事时给）、她自己的页面与近况、到期话头。原来每轮可能要等最长 4.5 秒的检索代理（问题生成 + 向量检索 + ReAct 工具循环）、回想缓存、人物事实提取和人物资料都删掉了；她说出口的近况、承诺、往事和群友的未完话头仍由投递后的抽取写，改为写进统一记忆，每条引用她那条发言作出处。会话重置时一并清空统一记忆里的这个会话。主动开口和私聊主动联系从统一记忆取她的近况、群页、这位朋友的页面和到期话头。
  - **回复审查认得记忆**：审查的证据契约原来只认对话里的编号，回复说“你上个月刚从苏州搬去上海嘛”这类她记得的事会被判成“对话事实缺少原文依据”而重写（审查模型自己都写了“受控资料明确记载”）。现在这一轮取到的人物和群的记忆逐行编进证据索引（`m1`、`m2`……），可以引用。
  - **xiaoqing_agent**：开新办事会话时取一次发起人的记忆（办事偏好和踩过的坑排在最前，加上在这里答应过他还没办完的事），写进系统提示的“你记得的事”一节、存在会话里，会话内逐字不变，提示缓存照常命中；办完写一条办事经过（原话、补充、执行的命令和结局、回复开头、结局），统一记忆据此留办事记录，夜间整理成“记账默认用微信”这类偏好。新配置项 `use_memory`（默认开）。
  - **xiaoqing_life**：每次定时检查后把新的经历、日记和查明白的事用稳定 ID 发布到统一记忆（`global`，来源记为网页文字或整理产出），夜间整理进她的自我页；聊天每轮的网上生活取用仍走 `life.turn_context`。
  - **三处重叠收掉**：
    - **话题摘要删了**。它每个会话每攒 6 条新消息就调一次模型总结最近 40 条，原来主要写进向量库给检索用；检索换成统一记忆后只剩三个读者：工具状态块里的“最新话题”（回复提示词里本来就有最近的聊天记录）、目标推导里消息没有文字时拿来兜底的话题名（现在兜底为“自然聊天”），以及交给网上生活的群话题词。现在话题词由统一记忆整理第一步顺带写下（话题 ≤12 字、关键词 ≤8 字、带用法标签，出处必须是群友自己的消息），聊天每轮从 `recall` 拿到后转交给 xiaoqing_life；前两处直接去掉。部署快照回放：一个群记下 7 个话题词（都是群友在聊的吃喝、数码和出行）；另一个群 200 条消息里只有 7 条是群友说的、其余都是其他插件的推送，记下 0 个。第一次回放时模型把推送（地震快讯、论文和 GitHub 趋势）也当成了话题，改为只认群友的消息、提示词写明推送不算之后没有再出现。
    - **同一件网上经历只说一遍**。她的自我页（统一记忆整理的）和 `life.turn_context` 每轮给的网上生活会写到同一条经历。`life.turn_context` 另返回 `shown_keys`（这一轮给了细节的经历、查明白的事和日记的键，和发布到统一记忆时用的键相同），`recall` 的自我页按行带上它引用的网上生活条目的键；聊天先取网上生活再拼生活块，自我页里引用到这些条目的行这一轮不放（整理出来的一行常概括两到四条经历，只要求全部给出时几乎从不生效），另有依据的行和一句话简介照常保留，提示词和审查拿到的是同一份；主动开口（群聊和私聊）的自我页同样按分享候选里的经历去重。没有把 `turn_context` 的挑选逻辑搬进统一记忆：它还要读小课题、档案、作品和“正在刷什么”，搬过去等于把这些再复制一份。
    - **同一个词只解释一遍**。本群黑话块（chat 从群消息里学的）和网上学到的说法（life 的词条）是两类东西，部署快照里 679 条对 4 条、没有重合的词，各自保留；聊天把本群黑话块这一轮按已确认的释义解释过的说法交给网上生活（`explained_terms`；本群只是猜测的不算，网上查实的意思照常给），那边同一个词不再解释、也不再推荐顺手用，但照常记下“在聊天里听到过”。表达提示本来就只在本群没有可用表达时补位。
    - 顺带删掉 chat 旧向量库里已经没人调用的部分：按会话查询、旧格式人物事实的改键迁移（部署数据里已经没有旧格式的记录）、查梗释义的 `word_def`（没有任何代码写这类数据）、规划器一路空传的向量库参数和它的定时保存。向量库现在只放管理员知识库。
  - **`/mem`**（Bot 管理员、私聊）：`status`、`stats`、`page`、`search`、`why`（出处原文）、`forget`、`consolidate`、`rebuild`；后两个在后台做，做完私聊发回结果。
  - 测试：`tests/plugins/xiaoqing_memory/`（范围矩阵、调用方矩阵、事件追加与换月与末行损坏、写入核对、取用的隐私与预算、整理各步的校验与回退、核对撤回、预算与代际、30 天有界增长模拟、话题词、`/mem`）、Core 契约测试、三个调用方各自的接入测试，以及三个插件都用真的去重测试（`test_xiaoqing_chat_online_life_dedupe.py`）。
- **规划器也看记忆**：要不要开口、从哪接原来在看不到记忆的情况下决定，记忆只在生成回复时才给，群里的梗、对方对她说话方式的要求都影响不到这一步。现在走规划器的轮次先从统一记忆取一次，说话的人的页面和群页一并交给规划器（说明它们是“你对说话的人和这个群的了解，包括约定和他们对你的要求”），生成时复用同一次取用。统一记忆里 `tone` 的定义从“只影响语气”放宽为“影响你和他说话的方式和分寸”。评测：`mem_group_joke` 改动前 3 次都没接上群里的梗，改动后 8 次都接上了（其中一次是在被点名后那句）；新增 `mem_quiet`（群友几天前让她在群里少说话）：规划器会想到“简短接一句、不刷屏”，接一句后不再插话，点名问她照常回；对照（那句换成无关闲话）里她插话的次数相近，整理时把这句记成了“群里的梗”且标了拿不准，所以只让她收着说、没让她完全不开口。没有为单个情形往提示词里加规则。
- **办事回复不再记成她的近况和承诺**：agent 回完“加好了，到点提醒你”后，投递后的生活记录抽取会把它记成她自己“还没办完”的承诺，下次开办事会话时 agent 也看到这条；部署快照里从办事回复抽出的近况、打算和承诺全是办事进度（“在帮他记账”“模型这会儿调不通”“稍后再试着完成任务”和一条提醒）。提醒、日程和后台任务由工具兑现，agent 自己的任务记录在跟，所以办事回复（`source=agent`）现在只用来记群友的话头、结掉已有记录，不新增她的近况、打算和承诺；迁移时也不导入旧系统里来自办事回复的这类记录。评测 `mem_promise` 换成她在聊天里能兑现的承诺（翻歌单找那首歌发给对方），记得是几天前答应的、没找到就照实说。
- **网上生活发布到统一记忆不漏条**：xiaoqing_life 每次定时检查后发布游标之后的新条目，再把游标移到这一刻。上网和睡前整理在后台跑，写下的日记、查明白的事带的是它开始时的时间：它和这次检查几乎同时开始（时钟精度内相同），或者手动 `/life` 跨过了一次检查时，这些条目早于游标，再也发不出去。现在有上网或睡前整理在跑时只发已经写下的、游标不动，下一次按稳定 ID 再发一遍。
- **统一记忆：用部署快照连续模拟多个晚上，修好六处**。之前的重放每天从零迁移、只跑一晚，而且放开了预算。改为在 11-12 快照的副本上用真实模型和每天 16 次的预算，按 30 分钟一次的定时检查推进模拟时钟：一组从上线那一刻起跑 7 晚，一组把 10-26 到 11-12 的聊天按原时间逐条写入、跑 18 晚。查出的问题和改法：
  - **夜间核对会删掉对的记忆**。同一批行隔一两晚就重核一次，判定有随机性：被删的 6 条里有 3 条先在页面上留了 5–10 晚，被删那晚判定的那句原文逐字支持（原话“我有一张健身卡”，页面写“他说自己有健身卡”这一类）。挑行先看取用次数，常被取用的行夜夜重核、别的行轮不到；“部分支持”改好的说法在下次重写页面时又从笔记写回去，有一行被改了五种说法。现在依据都核对过的行不再核对；核对过的笔记不因为后来的一次判断被撤回，判为不支持时只删这一行、撤回还没核对过的依据；部分支持时只依据一条笔记的，笔记也改成核对后的说法。核对时附上原话前面的几条聊天和每条的日期星期（抽取时模型看到了前文，核对时没看到；笔记里从“下周一”这类说法换算出的日期，不看日期核对不了）。
  - **写着日子的事过了还当“最近在忙”**。一次出差的车次、一场研讨会、群里约好的“明天中午”聚餐，30 天后显示得和当天一样。现在事件行带星期，提示词给出今天的日期，笔记和页面把时间写成具体日期；过了某一天就不再是眼下的事的笔记记下那一天（模型给的日期要能解析，不早于说话前一天、不晚于一年后，否则不用），过了那天带“写着的日子已经过了”，页面待重写、改成已经发生的说法或删掉，再留 30 天后结束。“最近在忙”“最近在做的”里两周前说的带“约 N 天前的事”。“很久以前的事”原来按被印证或被取用的时间算，每轮都取用的行永远不会变旧，改成只按说起和印证的时间算。
  - **上线当天消息最多的群排在最后**。积压一样多时按会话名倒序处理，消息最多的群没分到预算，人物页按旧数据原样追加（一个人 14 行，同一件事重复 2–3 遍），要等消息最多的群再有人说话才重写。现在群友说的话多的范围先整理；没有新事件的范围在夜间窗口里每天也重写一次待重写的页面。
  - **只有推送的会话也花调用**。一批里没有人说的话（只有她自己的消息和其他插件的推送）时不调模型，水位照样前移。
  - **群里提的要求到了私聊也生效**。有人在群里让她少说话，写页面时丢了“在群里”，私聊里也收着说。现在笔记和页面照写原话的条件和范围；私聊里读到的这个人在群里的页面每行带“在群里说的”。认人看 QQ 号：说话人现在的称呼和记得的称呼不一样时（改了群名片），抬头注明“同一个人，也叫……”（评测 `mem_rename` 三次里两次把改了名片的人当成另一个人，改后两次都认出来）。
  - **办事偏好记成了一次性的流水**。主要用户的人物页 11 行里 6 行是记账分类，含“某张车票记为差旅”这类一次性的。从办事经过里知道的关于这个人的事原来一律改记成办事偏好，现在照常记成关于他的事；办事偏好只记以后还用得上的固定习惯、默认做法、纠正过她的地方和踩过的坑，写页面时从办事记录里看出习惯才写。
  - 结果（同一份快照、同样的预算）：逐日写入的 18 晚里模型调用 126 → 53 次，核对 140 → 15 行，撤回 6 → 1 条（剩下那条是从相对说法换算的日期，原话有歧义），消息最多的群撤回 4 → 0；上线那组消息最多的群页面从 1167 字、5 对近似重复变成 463 字、没有重复，第一晚就重写完，7 晚核对 56 → 13 行；只有她自己推送的私聊抽取调用 0 次。另拿没参与调试的 11-07 快照从 10-20 逐日跑到 11-07（最终版本）：消息最多的群 10 条笔记、没有撤回，48 批只有推送的消息没花调用，3 天后过了日子的 6 行和 2 句简介都带上了标注。各组里都没有被核对通过后又被撤回的笔记；按引用的笔记逐条检查，群页面的每一行和群聊取用的每条引用都来自这个群或公共范围。新加的标注在私聊说话人块里约占 60 字，上线那组 15 行里因此少放 1 行（500 字的预算没有改）。抽取被拒的笔记绝大多数是出处不是本人的话（本地校验在起作用）。
- **统一记忆：发布前检查出的问题**（沿统一记忆、会话重置的调用路径做的复现；依赖扫描查出的问题见“部署、配置与工具”）：
  - **删掉的记忆还会被想起来**。`/mem forget` 删一条笔记后，页面上照它写的那一行不再出现，简介却没有核对依据，下一轮照样进提示词。现在取用时简介和各行一样要有依据；删笔记、删一个人或清空会话时，把页面上引用被删笔记的行和简介一起去掉（清空会话时包括自我页上照它的自我记录写的内容，哪怕那一句还引用着别处的笔记），页面空了就删掉。删掉的内容之后不会被任何写入方写回：正在进行的整理（模型调用还没返回）稍后返回时，被删的笔记、替换它的新说法和照它写的页面内容都不写；忘掉一个人之后，依据早于那一刻的、关于他的笔记不再写入，包括当时还没整理的旧消息，他之后说的照常记。
  - **长期记忆没清掉，重置却报成功**。`/xc 重置` 让记忆插件清空这个会话时超时或出错，本地历史清了，回复照样是“已重置”，旧的长期记忆留着。记忆插件不在时也一样。现在只有记忆插件确认清掉才算清成（聊天无从知道那边还有没有这个会话的东西，agent 办事也会往里记），否则如实说明没能确认长期记忆已经清掉；待清的会话记在 `memory_outbox.json` 里，清掉之前聊天不往这个范围推新消息，也不从它取用和查找（旧记忆不再进回复）；除了这个会话下一次推送和定时同步，任何会话来一条消息也会在后台顺手重试一次（至多每 30 秒一次），服务一恢复就清掉。
  - **模型答非所问，那批消息就永远不整理了**。夜间整理时模型的输出读不出 JSON，原来当成“这一批没有要记的”，水位照样前移。现在这一批不算整理过，下次再试；同一批连着三次读不出来才放过，免得它挡住后面的消息。
- **统一记忆插件整理**：删掉没人调用的代码（事件日志的 `max_seq`、存储的迁移标记、`wipe`、`mutate_notes` 等），合并重复的小工具（一天的秒数、夹在范围里的取值、一行是否还有依据的判断），统一记忆里重建页面的三处改用 `dataclasses.replace`，事件引用和笔记附加字段的过滤合成一个函数，`live_page`/`person_pages`/`append_fallback` 去掉传进来却没用的 `now`；整理和取用的全部输出在固定时钟下逐字比对，没有变化。抽取提示词里和评测剧本、真实个案对得上的举例（记账默认的支付方式、某张车票记成什么分类）去掉，只写类别；去掉后记忆组 13 个剧本 259/260、规则发现 0 条，端到端 `mem_agent_prefs` 开新办事会话后照样按默认的微信记账。
- **统一记忆的评测与回放**：
  - **评测**：`chat_eval` 新增 `memory` 组（预置几天前的对话，整理一次再问）：`mem_recall`（记得过几天去杭州面试）、`mem_update`（搬家后按新城市）、`mem_privacy`（私聊托付的事不在群里说）、`mem_public_private`（群里说的猫名私聊能接上）、`mem_avoid`（伤心事不主动提）、`mem_people`（分得清阿夏和阿杰的专业），以及端到端的 `mem_agent_prefs`（第一次说记账默认微信，整理并 `/agent new` 后再记账不再问支付方式）。进程内 6 个剧本在两次运行里机械检查都通过、评审各项 4–5 分（加上证据索引的修复后，回复里用到记忆时不再被审查打回）；`mem_agent_prefs` 第二次记账直接回“按你的默认付款方式记的微信”。每轮取用记忆的耗时 p95 为 4 毫秒（205 次，原来的检索最长要 4.5 秒）。网上生活新增剧本 `ol_meme`（群聊和私聊各一）：评测里给 xiaoqing_life 预置一张已判定的反应梗图，同步进表情库后，有人要表情包时她发的就是这张；进程内驱动的 `life.export_memes` 也接上了真的 xiaoqing_life。另用预置的网上生活数据走了一遍“经历发布 → 整理 → 自我页 → 聊天取用”，自我页写成她自己的口吻（“在了解天文摄影，看过新手三脚架怎么选，觉得价格有点心疼”），agent 的取用里没有任何网页来源的内容。和旧版本在同一时钟（`--timezone UTC`）下对比群聊、质量、生活、网上生活四组 29 个剧本，评审分合计 566 → 572，端到端（真实 main.py）的 agent 七个剧本和作息、主动开口剧本与旧版本的问题一致（文献检索失败没给替代、记账确认没复述分类、改了人设的剧本里凌晨说在上课，两边都有），没有新增问题；同一次运行里，聊天推进统一记忆的条数和聊天历史新增条数逐会话一致（另加每次办事一条经过），夜间窗口里的定时检查在当天预算用完后跳过模型调用、把新笔记确定性追加进页面。经真实 Core 再跑 `mem_privacy`、`mem_public_private`、`mem_people`：私聊托付的事没进群，群里说过的猫名在他私聊里接上，阿夏的专业答对；“那阿杰呢”被 agent 的分流当成办事接走，agent 只拿发起人自己的记忆，答不上来（记忆里有这一条，是分流的判断问题）。另请一个评审代理逐轮对读新旧实录：人设和连贯持平，分清人和场景明显更好，几处单轮差异（通知类剧本反复提醒日期、一个群聊剧本没提在查的小课题）发生在记忆块为空的轮次，属于采样波动，不是记忆引起的。评测脚手架：进程内驱动经 `MemoryBridge` 接上真的记忆插件并像 Core 一样写入调用方和范围；剧本可以单轮切到说话人的私聊（`chat="private"`）；`consolidate()` 步骤立刻整理一次（端到端驱动用一次运行专用的测试管理员发 `/mem consolidate`）；评审实录里列出预置的旧对话。
  - 评测：新增网上生活剧本 `ol_self_page`（群聊和私聊各一）：进程内驱动开跑前像运行中的部署里的定时任务一样把预置的经历发布进统一记忆，剧本先整理一次，自我页就引用这些经历，再问“最近都在刷啥”。和改动前在同一时钟（`--timezone UTC`）下同时跑群聊、质量、网上生活、记忆四组 37 个剧本，评审分合计 740 → 750，漏回和出戏没有增加；`ol_self_page` 两边都是满分（改动前模型自己也没把同一件事说两遍，去重省掉的是提示词里重复的那几行，由跨三个插件的测试保证）。新版本多出的规则发现在 4 个剧本里：3 条是审查打回草稿后重写、1 条是讲解回复偏长，这些轮次的提示词和改动前相同，最终回复正常。部署快照副本上重放迁移和整理：225 条旧数据导入、0 条被拒，22 次调用约 1.5 分钟，和之前相当。
  - 评测新增 6 个记忆剧本：`mem_cross_group`（一个群里说的事不带进另一个群）、`mem_rename`（改了群名片还认得是同一个人，剧本消息可以带 `nick`）、`mem_promise`（几天前答应的事记得，不说成刚答应）、`mem_legacy`（迁移来的重复旧事实）、`mem_avoid_private`（私聊里的敏感事私聊不主动提，群里更不提）、`mem_group_joke`（群里的梗）。预置可以写进剧本第二段的群，带 `kind` 的预置条目按上线那天的旧数据导入写入。全部 45 个进程内剧本跑一遍：新剧本 18–20 分（`mem_promise` 扣分在她补了一句“没法主动发消息提醒你”，记忆部分正确）；和上一次相同的 37 个剧本评审分合计 750 → 751，规则发现和上次同类。
  - **部署快照回放**（`scripts/run_xiaoqing_memory_consolidate.py`，2026-11-07 的快照副本）：4 个会话、734 条原始记录、225 条旧数据导入，0 条被拒；整理 23 次模型调用、约 2 分钟；8 份页面 19–257 字，每行都有出处、没有重复行。私聊里一件敏感的私事被放进“别主动提”，办事偏好进了“办事”一节。第一次回放发现其他插件以她身份发的消息被当成非法来源拒掉、迁移来的话题摘要被对象笔记上限误删，都已修好。在同一份副本上用真实模型跑一次夜间检查：核对 8 行，1 行原文支持、5 行按原文收窄改写、2 行过度解读的被撤回（把去年去过的展会写成了打算去）；同一晚再检查不重复做，用了 2 次调用。
  - **用部署里的真实场景重放，查出并修好四处**。把 11-12 那天两个群、一个私聊的 19 个场景（含一次主动开口）逐个接在真实前文上重放：统一记忆从当天零点的数据迁移、发布、整理而来，agent 做真实的接手判断但不执行工具。没有报错、回复全部过审查，agent 的接手判断和实际部署一致，群聊提示词里没有私聊内容。查出的问题：
    - 自我页去重在真实数据上几乎不生效（原先只在一行引用的条目全部给出时才不放，见上面“同一件网上经历只说一遍”），改为引用到这一轮给了细节的条目就先不放这一行。
    - 迁移来的重复旧事实在页面重写后仍以“刚记下”冒出来，一个人的同一件事在说话人块里出现 4 次。现在只有页面没引用、且在页面上次重写之后才记下的笔记才列为“刚记下”；重写时就有的笔记，是写页面时判断重复或不值得写的。
    - 近况、承诺和话头按写入统一记忆的时间算“多久以前”，上线那天导入的旧承诺会显示成“约几分钟前答应”。现在一律按原话说出的时间算。
    - 群页把梗词改写成了别的说法（“早睡税”写成“要罚红包”）。写页面时梗和称呼改为照原话写进引号；复跑 3 次页面都留下了原词，她接不接这个梗仍由当时的回复决定。
  - 再用同样的办法重放 8 天（10-31 到 11-12 里有真人消息的日子，每天从当天零点的数据重新迁移、整理）共 120 个场景：除 5 个早几天的图片和 QQ 表情在快照里已经没有原文件、没法重放外，没有报错，也没有被审查拦下的回复；agent 接不接手和实际部署的判断比，能重放的 115 个场景里 113 个一致，另 2 个是用户指出上一步办错了，实际部署当闲聊回了一句、重放判断为接着办事；说话人块里没有重复的行（拿修正前的坏样例对照，检查能报出来），群聊提示词和群里 agent 拿到的记忆里都没有私聊内容，承诺都按原话时间显示。和实际部署对照：有一天旧版本答应了群友的线下聚餐，新版本按人设婉拒；另一天实际部署在备用模型下把截图里另一个项目的消息误当成了群里在聊的那件事的起因，新版本没有混为一谈。
  - 统一记忆、只喊名字回预设短应答、部署设置只放 config 三项改动的验证：完整测试 7907 项通过、1 项跳过，Ruff、格式检查和 487 个源文件的类型检查通过；记忆组 13 个进程内剧本评审分合计 256/260、规则发现 0 条，端到端的 `mem_agent_prefs` 整理并开新办事会话后记账直接按微信；一份真实的部署配置经 Core 校验，定时目标按新来源解析出原来的目标群，提交前检查对全部文件无命中、暂存一个含私有值的文件时拒绝提交。全部 46 个进程内剧本（`--timezone Asia/Dhaka`，让她此刻处在下午课后的空闲时段）跑一遍，和改动前相同的 45 个剧本评审分合计 907 → 909；审查器校准放行 12/12、拦截 12/12（全量运行里一次 11/12，单独复跑两次都是 12/12）。用 11-12 部署快照的 18 个真实场景重放：没有报错和被审查拦下的回复，另一个群里只喊一声的那句走了预设短应答，agent 接不接手和实际部署一致，说话人块无重复、群聊提示词里没有私聊内容。发布前清理之后重跑了完整测试（7908 项通过、1 项跳过）、Ruff、978 个文件的格式检查、487 个源文件的类型检查和提交前检查（代码与文档无命中）；评测剧本和部署快照重放没有重跑。

#### 小青聊天与 Agent

- **只喊一声名字回预设短应答**：只喊名字多半是在看她在不在，要快。Core 不再把这类消息交给完整的聊天流程，xiaoqing_chat 的 `call_bot_name_only` 从 `bot_name_only_replies`（“在”“在呢”“嗯？”“咋了”等 12 句）里随机回一句，同一会话不连着用同一句，不调模型；这一来一回在发送确认后记进聊天记录，这个人接下来一分钟内说的那句算在跟她说，接着说的事没再点名也照样交给 agent；他紧跟着已经发了下一条（入站队列里还排着）时，这一声不应，直接接下一条。识别仍只认正好是名字和只 `@`，“小青？”“小青～”照常走聊天。评测的进程内驱动按 Core 同样分流；端到端剧本 `life_name_call`：喊一声回“在，咋啦”（日志里收到和发出在同一秒），接着没再点名的查词交给 agent 查好；`life_bursts`：“小青”立刻应一声，“我今天”“高数考试挂了”看完一起回。
- **主动开口：手里有内容再对着这个群说**。一个运行中的部署一周的 10 次主动开口，其中一个群 2 次没人接，另一个群 8 次里只换来一句“确实”和两次追问；10 句都是“某个东西 + 自己的感受”（“刚点开一个 150 首的华语经典合集，评论区已经不受日历管了，笑死”），被追问“都整理出点什么”时只能答“别的没什么印象了”。原因在材料：一条上网经历只留了标题、60 字简介和一句 40 字感想，起草时 12 次里 12 次照抄那句感想；长推送只有开头 160 字、没有图；当天小事只有一行字，而且每天都是同一类；起草的要求又是“说说感受”“没人接话也成立”。改法是把她手里的东西补齐，起草和自检的提示词跟着重写：
  - **经历留下可以讲的内容**（xiaoqing_life）：消化时每条经历多记一句原话，是这条内容里让她有反应的那一句（评论、弹幕、字幕或简介里的），出处必须在这条内容里并和材料逐字对得上才留；简介从 60 字放到 160 字。真实端点跑了 13 条经历，13 条都留下了核对过的原话（木卫四视频评论区的“好停车吗周末带孩子去看看”）。回复里只说一条经历时也带上这句原话和完整简介。
  - **候选不再只看“想分享”标记**：原来只给 24 小时内她在刷到时标了想分享的（一周 70 条里 3 条）。现在是两天内可说的经历（这个会话聊到才去搜的、标了想分享的、记下了原话的、喜欢的，按这个顺序）加上三天内刚查明白的事和刚更新的作品，至多 6 件，挑哪件、怎么说留到开口时对着听的人决定。记下了原话的经历只带她的态度，当时那句感想不再交出去。
  - **“听群里在聊才去搜的”只在聊到它的会话里出现**：话题词不带会话信息，原来这句话在哪个群、哪个私聊里都会写。现在聊天取用时带上这个会话的话题词（主动开口时是统一记忆里这个群还记着的全部，`recall(purpose="proactive")` 新增返回），对得上才写，也只有对得上才排在候选最前。话题搜不到、退回热门榜刷到的条目不再记成冲着话题去搜的。
  - **推送的全文和图**（xiaoqing_chat）：其他插件的推送另存一份全文（至多 3000 字）和本地配图路径（`life/push_log.json`，每个会话 6 条、一天半）。她想就推送说点什么时看的是全文；有配图时用 `vision` 路由看一遍，把图上看得到的东西写成文字存下来，起草和自检用的是同一段文字。
  - **当天小事有细节、不重样**：每件小事多一句细节（“室友用纸盒扣住拿出去，自己站在椅子上不敢下来”），她说起或被追问时照着说；生成时给模型看前四天的记录，并要求几件事来自生活的不同方面。原来连着四天都是“课上抄漏 / 画反 + 糖醋里脊 + 熄灯后看动画”。
  - **她看得到自己前几次说了什么、有没有人接**：节奏记录里留最近 5 次主动说的话，开口前连同之后三小时里谁接了什么一起给她。最近群聊从 12 条放到 40 条。
  - **提示词**：起草改成说事情本身（是什么、哪一点好玩或没想到，原话、数字和细节直接说，值得点开的带链接；这个群聊过的事有了后续就接着那个话头说；想知道大家怎么看就问出来）。自检改成核对事实都在材料里、像她本人、不重复；拦下时把理由交回去重写一次。
  - 在部署快照的 11 个真实时刻上用现在的代码端到端回放（真实模型，每个时刻 2 次，上网经历并入真实跑出来的 13 条）：22 次都发了出去，其中 2 次是自检指出一个不准的时间词后重写通过的。一个群三个时刻的 6 次都接回群里聊过的话头并带链接（“之前聊 Computer Use 我去搜了下……评论说‘给AI配刹车，比给它能干更实在’”）；另一个群有带原话的分享（“弹幕一句‘固拉多 VS 盖欧卡’”）、图里的内容（“山谷里还有一小片灯光”）和有细节的小事（“画上弦月被同桌笑了，说像一瓣橘子，还给我补了两片叶子”）。升级前记下的经历没有原话，这些经历仍带当时那句感想；回放里快照没有统一记忆，群页为空、话题词是按聊天记录手写的。
  - 端到端剧本 `life_proactive`（真实机器人进程和真实定时检查）：地震插件的推送连同两张地图进了推送记录，图上的内容写成了文字；16:20 的定时检查里她说的是“家里发来小黑的照片，它趴纸箱里只露半张脸和一只爪子，像箱子长了猫”，节奏记录里记下了这句话。
  - 评测脚本两处修正。预置的“今天的经历”原来从 0 点排起，下午四点前开跑时第一条落在 05:00 换日之前，被如实说成“昨天”，`ol_yesterday` 两个剧本因此判成编造；现在从换日排起。端到端的 `life_proactive` 原来把群里出现的第一条消息当成她的开口，其他插件的定时推送先到就提前结束；现在以机器人日志里的 `proactive.send` 为准。
  - 验证：完整测试 7924 项通过、1 项跳过，Ruff、格式检查和 488 个源文件的类型检查通过；网上生活组 17 个进程内剧本加 `daily`（回复现在也带当天小事的细节和经历里的原话）规则发现 2 条（都是梗图剧本），评审分除一处外都在 4 分以上：`ol_recent_group_p` 的一致性 3 分，评审把预置里确有的“雨夜京都”当成了编造。
- **审查：她描述自己看过的视频、图片时，能拿她的上网记录当依据**：审查模型把“歪着头盯雪花”这类对她刷到的视频的描述列为视觉陈述时，本地核对只在对话里找依据，找不到就打回，删掉这几处后发出去的话以“还有个……”开头、下一轮也接不上自己刚说的视频。现在视觉陈述的依据也可以出自她的受控资料（人设和生活记录，人物陈述本来就按它核对）。这是改动前就有的问题，只在审查模型把这类描述归为视觉陈述时出现，评测里网上生活组掉分（`ol_recent_group` 三次里两次 11 分）查出来的。
- **作息：“几点的课”也算问她的作息**。记忆评测里“你明天几点的课”三次都答“课表我这儿没记录”：判断是不是在问她作息的规则认“几点上课”，不认“几点的课”“什么时候的课”，课表没交给模型。改后两次都答“明天早八”。
- **人设示例只留最好的**：示例会被照着学，〔聊天〕里删掉三条。
  - “这游戏新出的角色值得抽吗 → 没玩过 而且我抽卡那手气 你最好别听我的”：这条放在“有立场”那组对照里，回复本身没有立场。
  - “黑洞里面到底是什么 → 不知道 真没人知道……”：天文是她的专业，这条却以“不知道”开头。
  - “发张自拍看看 → 想得挺美”：和“想得美”几乎重复。推掉自拍仍由“身份与边界”一节和看展那条示例管。
  - 在部署快照上本地重放群聊对照，每组 8 次。删掉前两条之后，她在没看过的事上先说缺口、末尾补“得看实测”的比例没有变化，也没有因此编出自己不知道的事：问 DLC 要不要钱时，三组都是去问发消息的人。删这几条是为了示例质量，不是用来修那个习惯。
- **分流：问她记得的人和事走聊天**。“那阿杰呢”这类问题原来被分流给 agent，agent 只拿发起人自己的记忆，答不上来。判断提示词里“需要个人数据时选 task”把这类问题也算了进去。只调分流模型的探针（每句 5 次）：改前问记得的人和事 10 次里 9 次判成办事；把“问你记得的人和他们说过的事”写进闲聊，“个人数据”写明是存在工具里的日程、账本、文件之后，问记得的人和事 30 次全判成闲聊，记账、查账、天气、日程、查论文、提醒，以及“我上周让你提醒的那件事是几点来着”这类回忆口吻的查日程、查账，60 次里 59 次判成办事（没有办事会话、刚加的日程就在最近聊天里时 5 次里 4 次，改前也是 3–5 次）。经真实 Core 跑 `mem_people`：“那阿杰呢”分流为闲聊，答出阿杰学计算机。

#### 冗余检查与逐文件通读

- **全仓库冗余检查，并留下一道门禁**。用 vulture（没人调用的代码）、pylint 的相似代码检查和一个按语法树比对函数体的脚本扫了 `core`、`plugins`、`scripts` 共 18 万行非测试代码，再逐条核对引用。结论是存量不多：没人调用的代码工具报了 15 处，核对后都是误报（XML 解析器回调、Windows 启动参数、枚举成员）；没人读的配置字段 0 个；没人导入的模块只有 arxiv_filter 手动运行的离线训练脚本；函数体完全相同的函数 14 组。处理的：
  - `core/app/plugin_context.py` 里同一个闭包写了三遍（网上生活、统一记忆、agent 三组能力各一份），收成 `_declared_service_caller` 一个方法。
  - arxiv_filter 的 top-k 相似度打分在推理和训练里各有一份，训练改用推理那一份，两边的分数出自同一个实现。
  - 小爱和网上生活各自实现了一遍“凭据目录只给当前用户、凭据文件 0600 原子写入”，以及“带敏感标记的私聊发送”。前者移到新的 `core/shared/atomic_store.py`，后者是 `core.sdk.plugin_base.send_sensitive_private`，两个插件都改为调用它们。
  - 没动的：部署用的启动脚本和 UAT 脚本里相同的 Windows 作业对象代码（两个脚本要能各自单独运行）；几个插件各自的三五行配置取值函数；有文档、按版本计划删除的旧数据迁移。
  - 新增 `scripts/check_redundancy.py` 和对应测试：非测试代码里出现两个函数体一模一样的函数（8 行以上）时测试失败，有意保留的在脚本的 `ALLOWED` 里登记原因。
  - 验证：完整测试 7930 项通过、2 项跳过，Ruff、格式检查和 489 个源文件的类型检查通过。
- **逐文件通读**：工具只能找出写法完全相同的函数；这一步把 `core`、`plugins`、`scripts` 的 18 万行分成 26 块逐文件读完，记下“同一件事写了几遍”“没人用的东西”“文档和代码对不上”三类共 1044 条（重复、没人用的代码、文档和代码对不上、可疑的逻辑），再逐条对着代码核实，每一条都给了结论：改了、之前已经改了、核对后不是问题，或者不改并写明原因。
  - **改了行为、修掉的错**：
    - Pendo 网页的任务和日程统计按 `%W` 分周，日记、笔记和每周记账小结按 ISO 周，同一个 2026 年 3 月里一边是第 11 周、一边是第 12 周，跨年的那一周还会被拆成两段。现在都用 `plugins/pendo/utils/time_utils.py` 的 `iso_week_key`（`YYYY-Www`，ISO 周）。
    - Pendo 记账洞察的汇总和主查询共用筛选条件，统一去掉分类首尾的空白。删除日程集合时连带删除的子日程也会递增 `version`。
    - qingpet 送礼双方得到的友情点没有记进资产账本（装扮购买、金币都记了），现在记为 `friendship_points` / `gift`。冷却提示里的动作名原来是英文键（“feed冷却中”），送礼数量超限提示成“单次购买数量”，称号“宠物大师”的说明和实际条件（成熟期且照顾评分 0.9）不符，都改了。
    - 各插件手写的 `ord(c) < 32` 控制字符判断有 17 处，其中 12 处漏了 DEL（codex 的路径、会话标题和 arXiv 链接，astro_tools 的天体名，小爱的字符串参数，Pendo 的上传文件名，Minecraft 的主机名）。全部改用 `core.shared.text.has_control_characters`。
    - `/life ?` 在 `plugin.json` 里声明了，插件自己的别名表里却没有；补上，等同 `/life help`。
    - 插件第一次加载时，`init` 拿到的能力是空的：建上下文时去登记表里查声明，而这一代要等 `init` 跑完才登记（热重载时查到的是上一代的声明）。Pendo 因此在启动后不订阅配置热更新，要等插件自己被热重载一次才订阅。现在 `init` 的上下文按正在加载的这一代的声明建。
    - Pendo：`/pendo export <文件名> 明天` 原来把“明天”当成类型名，报“未知导出类型”，现在按时间范围处理；规则解析认识“本周五”“这个星期五”，和“这周五”落在同一天；提醒时长里的“一百二十分钟”“一百二分钟”都读成 120 分钟（原来自带的中文数字解析把“一百二”读成 102）；撤销删除后重建提醒时，库里的提醒时间不是合法 JSON 的条目按没有提醒处理，不再让整次撤销失败。
    - xiaoqing_agent 的 `read_image`：视觉模型把结果放在分段列表里返回时，原来按“返回空结果”报错，现在取其中的文字。
    - xiaoai：设备规格里 `type` 字段不足四段、又没有说明文字的一项，原来抛 `IndexError` 中断整个设备发现，现在这一项名称留空。
    - jupyter：执行被取消时清理任务自己报错，原来这个错会顶掉取消；现在记审计后照常取消。
    - codex：超长输出发到 QQ 的预览原来截两次，第二次可能把第一次留下的截断标记切掉；现在只做一次头尾截断。由最终回复消息触发归档时的提示也和最终文件超限时写成同一句。
    - xiaoqing_chat：会话的 Heartflow、PFC 状态和目标文件里某个数字字段损坏时，原来整个会话的状态读不出来，现在这个字段回到默认值；表达反思队列里某一条损坏时只丢这一条。agent 取被引用的消息时也认协议端写在 `message_id` 字段里的 ID。
    - xiaoqing_life：超过一小时的视频，“弹幕最密”的时间点原来写成 `75:00`，现在是 `1:15:00`。
    - Core：凭据撤销用的安全回调通道声明“回调必须同步”，这道检查却看不到回调的返回值，异步回调会被悄悄丢掉；现在会被记为失败，其他回调照常收到。配置里 `timezone` 是空串或 `null` 时，启动时的调度器和热更新一样回到 `Asia/Shanghai`；`PluginContext.get_config` / `get_secret` 在设置里的 `plugins` 不是映射时返回 `None`，不再抛 `AttributeError`。
  - **用户看得到的文字**：
    - Pendo：`/pendo settings <未知项>` 的提示列出完整的设置清单；`/pendo help web` 补上 `widget-revoke`，`/pendo help ledger` 补上 `ledger record <JSON>`，`/pendo todo add` 的用法补上 `[remind:时间,时间]` 和 `[#标签]`；日记详情里情绪不在表中的旧记录，表情由 😐 改为 📝，和列表一致。
    - qingssh：`/ssh add` 的成功消息和其他添加方式用同一个模板；提示里的旧命令名（`/ssh添加`、`/ssh列表` 等）统一写成 `/ssh add` 这类现在的写法；`/ssh help` 的会话内部分补上 状态、历史 和 `!!`。
    - astro_tools：`/astro convert`、`/astro const` 不带参数时列出全部单位和常量别名（别名本来就能用，只是没列）。
    - xiaoai：账号和设备绑定不一致时提示 `/小爱 登录`（原来写的是 `/米家 登录`）。qingpet：旅行中不能互动的提示不再把“用法: /宠物 召回”说两遍。adnmb：帮助里写明 `-p` 只配合 `-t/-m/-c/-d`。
    - agent 的本机工具在发起人失去权限后给模型的说明改为“没有使用 /shell 的权限”：这项权限跟随 `/shell` 的声明，原来写死了“不是 Bot 管理员”。
  - **读取命令前缀只有一种读法**：消息解析、agent 代发命令和聊天的“是不是接着说”原来各读一遍 `command_prefixes`，对空列表和空串的处理不一样；现在配置层保证它能用（见升级须知里的 `command_prefixes` 一条），三处共用 `core.sdk.message.configured_command_prefixes`。
  - **跨插件各写一遍的，收到 core**：浏览器 UA（`core.shared.bounded_http.BROWSER_USER_AGENT`）、代理地址校验（`validated_proxy_url`）、“https、主机在名单里、不带用户信息、默认端口”的地址检查（`split_https_url_on_hosts`，twitter、earthquake、flickr、apod 共用）、从模型输出里取 JSON 对象（`core.sdk.ai.first_json_object`，答案包在代码围栏里时先取围栏里的）、损坏文件改名留底（`core.shared.atomic_store.quarantine_corrupt_file`）、中文数字（`core.sdk.args.chinese_number`：聊天里算式核对和约束提取各一份、Pendo 一份，共三份收成一个函数，“一千五”“三万五”这类省略写法各处结果一致）、二维码图片段和发起人 QQ 号（`core.sdk.plugin_base.qr_image`、`requester_user_id`）、配置取值（`config_bool` / `config_int` / `config_float`）、Bot 名字（`resolve_bot_name`）、星期名（`core.shared.constants.WEEKDAY_NAMES`，聊天、统一记忆、网上生活和评测原来各写一份）；`bounded_external_text` 的 `max_bytes` 不传时是 `max_chars * 4`。
  - **结构清理**。通读里记下的几处“同一件事有几套写法”，各收成一套：
    - **插件只有一条加载路径**。原来有两条：没有事件循环时走同步的 `load_plugin`，再由 `wait_inits` 汇合初始化；有事件循环时走热加载用的候选代路径。实际启动一直走后者，前者只有测试在用，却带着一整套自己的机制（待发布表、初始化任务表、回滚收尾任务、`wait_inits` 的共享批次）。现在启动就是 `await plugin_manager.load_all()`，和热加载是同一趟收敛；同步 `load_plugin`、`wait_inits` 和那套机制删掉，插件代管理模块 从 3039 行减到 2439 行。卸载、重载、回滚里五处各写一遍的“把这一代从路由、服务和登记表里摘掉”收成 `_forget_plugin_generation` 一个方法，哪些场合保留隔离标记和名字归属写在它的说明里。只测同步机制的 24 个测试删掉，其余改成走实际的启动路径。
    - **命令权限只存一份**。`CommandSpec` 去掉 `admin_only`，一定带着 `plugin.json` 里的命令声明（`CommandSpec.from_manifest`）；分发器和路由里“命令没有声明时按 `admin_only` 判权”的回退删掉。`plugin.json` 里的 `admin_only: true` 写法不变，仍然归一成 `permission: bot_admin`。
    - **入站服务器不再自带事件分发器**。`InboundServer` 的分发器一律由 `InboundManager` 建好交给它；“没给就自己建一个、第一次收到事件时自己启动、重启时重建”的独立运行模式只有测试在用，挪到了测试辅助里。WebSocket 事件处理里只有测试会走的“直接给字典”分支也去掉。
    - **Pendo**：网页端五处各写一遍的严格 `YYYY-MM-DD` 解析收成 `plugins/pendo/utils/time_utils.py` 的 `parse_strict_day`（统计页的日期范围原来接受 `20260102` 这种紧凑写法，现在和其他入口一样只认带连字符的），“日期或日期时间取日期”两份收成 `plugins/pendo/web/utils.py` 的 `parse_iso_date`。命令参数分词四份收成 `plugins/pendo/utils/validators.py` 的 `shell_tokens`：搜索、笔记列表和导出现在和待办一样，词里的撇号（`don't`）不再被当成没闭合的引号；导出参数里引号没闭合时会报错，原来是按空格硬拆。记账的 `key:value` 字段提取两份合成一份。
    - **qingpet**：每日次数和冷却原来由三处判定（`action_quotas` 表、`users` 表里的当日计数和上次时间、小游戏自己的 `minigame_cooldowns` 表），照料动作和互访还会两处各判一遍。现在只看 `action_quotas`，送礼和小游戏也记在这张表里；`users` 表的当日计数照旧累加，只用来展示和发称号。群配置里没有任何行为读取的 `natural_trigger_enabled` 去掉。
    - **arxiv_filter**：句向量编码器的加载和截断长度、编码（归一化、有 CUDA 时半精度）、“标题 + 摘要”文本的拼接，训练和推理里原来一共写了五遍，现在都用 `inference/shared.py` 里的一份，两边看到的输入不会再各走各的。摘要为空时两边原来差一个行尾空格，现在一致。
    - **xiaoqing_chat**：三份防抖落盘调度（聊天记录、动作历史和规划状态、媒体注册表）收成 `_schedule_debounced` 一个函数；表达库和黑话库各自实现的“基线 + 增量合并”收进 `expression/baseline_store.py` 的 `BaselineMergeStore`，两个库只留各自的记录解析和字段合并规则。规划器不再自己落盘：`run_pfc_once` 只改调用方给的状态快照，回复确认送达后由 `commit_planner_snapshot` 写回，原来只有测试在用的直接落盘参数和一路的脏标记删掉。
    - **几部分的送达结果只有一条合并规则**：任一部分明确没发出去就算没发出去，全部确认才算送达，其余算未知（`core.sdk.delivery.merge_delivery_outcomes`）。agent 的任务交付状态本来就是这样；命令回执原来在“部分送达”时记未知，现在和命令由本人直接发送时一样回滚，之后可以重来。
  - **删掉的没人用的东西**：
    - xiaoqing_chat 反思会话的 `bad_reply_pattern` 类型和它写的“长期规避”名单：没有任何代码创建这种会话，部署数据里名单全是空的。连同 `reflection.max_avoid_patterns` 和回复策略里的“长期规避”一段一起去掉；旧策略文件里的这个键在下次读取时自动丢弃。
    - xiaoqing_chat 的 `expression.max_injected`（代码里每轮恒取一条，配置不起作用）、规划结果 `PlannedAction` 里三个不起作用的字段和它们一路传下去的参数、规划器里走不到的动作别名表和几个只写不读的状态字段。
    - xiaoqing_life 只有测试在调的 `bilibili.hot_comments`、小课题事件里传了不存的 `reason` / `correction`、经历写入统一记忆时永远为空的 `day`。
    - 照抄 core 的定义：`plugins/chat` 的 JSON MIME 策略、Pendo 自己写的“带敏感标记的私聊发送”，改为引用 core。`core.sdk.plugin_base.__all__` 补上文档里一直当公开接口写的 `bounded_external_text`、`has_control_characters`、`gather_bounded`。
    - 接入统一记忆后没人调用的代码：chat 旧存储的 JSON 读取（`_loop_from_json`、`_entry_from_json`）和 `SelfEntry.visible_in`、`write_if_profile_generation`、`MEMORY_RETRIEVAL_TIMEOUT`、只剩测试在用的 `jargon_context` 包装、生成器里没人读的 `max_context`、知识库索引里没人调用的 `MemoryDB.delete`、旧事实抽取留下的 `extract_named_list_field`，以及 Core 插件注册表协议里没有调用方的 `has_capability`。
    - 几个函数去掉传进来却没用的参数：`reset_transient_conversation_state` 的 `data_dir`、回复上下文块的 `event`、网上生活 `episode_rows` 的 `tz`。
    - 几处讲改动经过的注释改成描述现状。
    - 各插件里没人调用的函数、参数、字段和常量，只为旧数据或旧配置写法留着的读取分支（见升级须知里的“配置和数据格式的变化”），以及 Pendo 五个从未抛出过的异常类、提醒服务的进程级单例（提醒轮询和聊天命令共用同一个实例）、qingpet 数据层里恒不生效的 `daily_coin_limit` 参数、qingssh 新导入条目里没人读的 `from_ssh_config` / `ssh_config_host`。qingssh 的 ProxyCommand 里 `-p` 只接受 1–65535 的十进制写法，其余按“不支持的跳板配置”拒绝。xiaoqing_chat 行为配置去掉“`reflection.ask_per_check` 不超过 `max_pending`”这条校验：前者是每次问几条表达，后者是复盘会话的上限，两个数没有关系。
  - **没有合并的**（各处的差别是有意的）：
    - 六个插件“下载图片、校验、缓存”的流程（公共的三步已经在 core，剩下的是各插件自己的策略：命中缓存后是否复核、是否允许动图、失败时返回还是抛错）；color、earthquake、twitter 读取小状态文件（失败后的处理各不相同）；小爱出粮数量的中文数字（拦截型校验，只认 0–99，认不出就拦）；codex 和 ads_paper 的损坏文件留底（是复制，原件必须留在原处）。
    - xiaoqing_life 五个“预算 → 模型 → 解析”流程（各自的提示词、校验和失败处理都不一样，只是形状像）；`core/sdk/public_errors.py` 和 敏感操作审计模块 各有一条相同的 request_id 正则（合并要给后者加一个只为此存在的判断函数）；jupyter 清理输出时删掉控制字符，core 的同类函数是换成空格，行为不同不能直接换；`PluginManager.reload_plugin` 只有测试在调（实际运行只用 `reload_all_plugins`），是公开接口，留着。
  - **验证**：
    - 结构清理之后：完整测试 7904 项通过、2 项跳过，Ruff、格式检查、491 个源文件的类型检查和重复代码检查通过。用评测的 live 驱动启动真实 `main.py`（测试配置 + 假 NapCat）：34 个插件全部经新的加载路径发布，日志里没有加载错误，停机时 34 个全部正常卸载。
    - 通读记录逐条处理之后：完整测试 8064 项通过、2 项跳过，Ruff、格式检查、492 个源文件的类型检查、重复代码检查和提交前检查通过。arxiv_filter 四个本地模型改动前后的推理结果逐位相同；qingpet 用部署的数据库的副本读取正常。真实机器人进程端到端跑了 8 个剧本（记账、日程、提醒、各插件代办、只喊名字、人设、接梗、日常），办事全部完成，聊天三组的拟人、参与和对象判断都是 5 分。
    - 发布前最后一轮：完整测试 8082 项通过、2 项跳过（在 aiohttp 3.14.5 上；按 CI 的严格跳过门禁运行，退出码 0），Ruff、格式检查、492 个源文件的类型检查、重复代码检查和提交前检查通过；qingpet 用部署的数据库的副本升到第 7 版后数据和完整性检查无误。

#### 部署、配置与工具

- **只属于这个部署的设置只放 config**：原来定时任务的目标群只能写在 `plugin.json`，部署机靠同步脚本的保留清单留住自己那份，仓库更新这些文件时要到部署机上手工合并；小青行为文件里的值会盖过 config；Minecraft 服务器写在插件目录的 `config.json`。现在：
  - Core 执行定时任务时按“部署配置 `plugins.<插件名>.schedules.<任务 ID>.group_ids` > `plugin.json` 条目 > `default_group_ids`”取目标群，每次执行时读取，`/reload` 后生效；部署配置里写的值不合法时这次执行跳过并记下是哪个路径；目标群不合法的日志里还写明出自部署配置、`plugin.json` 条目还是 `default_group_ids`。Minecraft 判断“本群收不收日志转发”也按同样的来源。
  - 小青的配置以行为文件为底、`config.plugins.xiaoqing_chat` 逐层覆盖。
  - Minecraft 从 `config.plugins.minecraft.servers` 读服务器，插件目录下旧 `config.json` 的回退删掉。
  - 评测和重放用的配置去掉各插件的 `schedules`，xiaoqing_chat 只保留 `ai`，评测所在机器的部署配置里的目标群和覆盖不会带进评测。
  - arxiv_filter 插件目录里的 `config.json` 没有动：里面是模型路径、阈值和代理，部署上要改时用 `ARXIV_MODEL_PATH`、`ARXIV_PROXY` 环境变量覆盖。
- 新增 `scripts/check_private.py` 和 `.githooks/pre-commit`：从本机 `secrets.json`（8 个字符以上的字符串、6 位以上的数字）、`config.json`（6 位以上的数字和用户目录）和 `config/private_terms.txt` 收集私有值，要提交的文件里出现就拒绝提交，只报文件和字段路径、不打印值；两份 `.example` 里本来公开的值不算。`--all` 检查全部文件。钩子以可执行文件入库，`.gitattributes` 加上 `.githooks/*` 和 `.dockerignore`，检出时按 LF 换行。二进制文件也检查：按字节查元数据里常见的 UTF-8 和 UTF-16 写法，命中处前后紧挨着字母或数字的不算（要求独立成词才算命中）。
- **依赖**：发布前的依赖扫描结果见升级须知里的 `aiohttp` 一条；`aioresponses` 还按 3.14 之前的签名构造响应，测试里用一个薄封装补上新加的参数。
- **脚本**：`scripts/` 里去掉没有任何地方引用的 `clean_pycache.sh`；`run_full_uat.sh` 只是切到仓库根目录再转给 `run_full_uat.py`，并进 Python 入口（相对路径参数照旧按仓库根目录解析），文档里的命令随之改写；`run_xiaoqing_life_session.py` 的 `--routes-from` 只复制路由，不再复制早已不用的 `model_aliases` 和插件级密钥。

#### 文档与测试

- 通读里查出的文档和代码不一致，按代码改正：arxiv_filter README 的推理 CLI 示例用了不存在的 `--input`；xiaoqing_life README 写小课题“最多同时 2 个”（默认 1 个）、域名清单漏了扫码登录和评论配图用的域名、`/life run` 跳过什么在三处写法各不相同；xiaoqing_chat README 的 `memory.top_k`、深度对话“更低温度”、`fallback_idle_replies` 的适用范围和 `/xc config` 里两行标签；xiaoqing_memory、codex、qingssh、qingpet、Minecraft、小爱、astro_tools、echo、smalltalk、bot_core、color 的 README 各有几处；`docs/07` 中英文对 `BoundedFileCache` 的描述；以及二十多处过时的模块说明和注释。
- 文档补上统一记忆在总览、文档索引和 capability 表（`memory`）里的条目（中英文），聊天测试指南去掉已删除的话题摘要、事实提取和人物资料的测试项。13 处指向带图标标题的页内链接按 GitHub 的锚点规则改正（之前点开停在页首）；文档里的插件总数更正为 34（上一版写 32，实际已是 33）；`pyproject.toml` 里 `ml` 依赖组的注释去掉并不用这些库的 xiaoqing_chat；xiaoqing_chat README 的“改口”一段改为说明统一记忆的做法（原文还在讲已删除的人物事实抽取）。
- 测试：测试文件 `test_xiaoqing_planning_retrieval_scoring.py` 按内容改名为 `test_xiaoqing_planning_scoring.py`；xiaoai 轮询测试的回答时间改在轮询时取，并行测试负载高时不再偶发失败。

## 5.2.0 — 2026-11-11

### 升级须知

- AI 配置：各插件的 `ai.routes` 可以只写模型名列表（`"chat": ["gpt-terra", "deepseek-flash"]`），原来的对象写法照常可用；温度、输出预算、超时和重试不写时取插件在代码里声明的默认值。Core 不再按模型名特判：只认 `max_completion_tokens` 的供应商在 `providers.<名字>.max_tokens_field` 声明，采样参数固定的模型在 `models.<名字>.fixed_sampling` 声明，自定义配置里用到这类模型时需要补上。`config/config.json.example` 已按新写法重排。
- xiaoqing_chat 发行的行为配置有三处变化。主动开口打开了（`proactive.enabled` 为 `true`，5.1.0 为 `false`）：沿用发行配置的部署会在这条定时任务的目标群（未单独指定时是 `default_group_ids`）里主动开口，不需要时把 `plugins/xiaoqing_chat/config/xiaoqing_config.json` 的 `proactive.enabled` 改回 `false`。审查改为按风险触发（`reply_check.llm_checker_mode` 为 `risk`、`enable_semantic_checker` 为 `false`、`max_regen` 为 `1`）。`chat` 路由的采样默认值为 `temperature` 0.8、`top_p` 0.6。
- 新增 xiaoqing_life，默认关闭；`config.plugins.xiaoqing_life.enabled` 打开并配置 `ai.routes.reasoning` 后生效（梗图判定另需 `vision`）。xiaoqing_agent 读图用 `vision` 路由，省略时 `read_image` 不可用。
- `scripts/sync_to_remote.sh` 把 `config/config.json` 连同源码一起同步并校验摘要，密钥和运行数据照旧独立保留。需要由生产环境自己维护的文件（比如带群号的 `plugin.json`）写进 `scripts/sync_to_remote.local.sh` 的 `PRESERVE_REMOTE_FILES`。

### 变化

- xiaoqing_chat、xiaoqing_agent、xiaoqing_life 发布前整体检查。先用 `chat_eval` 的群聊与质量剧本（13 个、170 轮，真实模型）和 5 个 agent 端到端剧本跑基线，逐条看实录，按看到的问题改，改完复跑：
  - **句尾的垃圾词**：基线和对比采样里，每百条回复有一两条在句尾带出模型语料里的垃圾站名（“因为它困鸭 亚洲AV”“你们玩得开心俺也去”“累成这样 白小姐”）。同一批 24 句输入反复采样对比：`temperature` / `top_p` 为 0.8 / 0.9 时约 1.3%，0.8 / 0.8 和 0.6 / 0.8 时少一些但还有（0.6 / 0.8 下 360 条里 2 条，复跑里又出了一条“吃饭去吧助赢”），0.8 / 0.6 时 384 条里没有，而且同一句输入 8 次采样有九成不重样，比 0.6 / 0.8 还多：管这条尾巴的是 `top_p`，不是温度。`chat` 路由的默认采样改为 0.8 / 0.6；发出前再过一遍 `strip_junk_tail`，句尾出现见过的这类词（对话里本来就在说的除外）连同后面几个字一起去掉。
  - **心里的盘算不说出口**：规划器的想法原来以“你为什么要回复这条消息”交给生成，模型偶尔把理由当成答案发出去（“因为阿梨发的拉面图写着‘深夜’，但现在才六点，这个反差挺好接话的”）。这一块改成“你刚才心里的盘算（只帮你定方向……）”；私聊和被点名的轮次没有经过规划器，不再塞一句“用户直接发起对话，需要回复”。本地加一条 `narrated_motive_check`：没人问原因，回复却以“因为”起头时重写。
  - **表情不是每条都想带**：可发素材和标记写法每轮都摆在提示词里，基线约三成的闲聊带了表情标记，再靠代码去掉。现在只在对方要表情、要图时一定给；平常她最近 6 条没带过装饰才有三成机会给，其余轮次提示词里只有一句“这一条只发文字”。发出去的表情包也算装饰。复跑里带表情的回复从 18 条降到 6 条（约 115 条回复）。
  - **长内容怎么分条**：“写个 800 字的检讨”被拆成三条、每句的句号都被去掉、一句一行；讲解被从逗号处拆开（“……如果键可能不存在 / 可以用 d.get……”）。现在她自己用空行分了段就一段一个气泡，段内的句子和标点不动；一整段的长内容按句子分成几条、句子连着写；对方要的是一篇有篇幅的成品时整篇作为一条发出。超过 80 字的气泡不再去行尾句号。
  - **安慰不像客服**：基线里对方难受时几乎都是“复述 + 替他总结感受 + 追问”（“面试前紧张很正常，你面的是什么岗位呀？”“……肯定不好受。我陪你待会儿”）。人设卡加一条朋友的反应是什么样，并加一节“同一句话的两种接法”，把客服的说法和她的说法并排放（例句不用评测剧本里的句子）。第一版例句多是问句，复跑时她变成只甩一个问题、被评审指出像做笔录；改成先有一句站在对方那边的话、问不问都行之后，同一批输入的回复是“组会开成批斗会了？老板骂了多久啊”“面试官又不是来抓你背书的……”。
  - **对方连着发几条时等他说完**：Core 按“群 + 用户”串行处理消息，同一个人后发的几条排在队里，处理第一条的插件看不到，“小青”“我今天”“高数考试挂了”会各回一句。Core 新增 入站消息登记模块：两个入站通道在事件进队列时登记、开始处理时注销，经新的 `inbound_backlog` capability（只签发给 xiaoqing_chat）只能查到当前发送者自己在本会话里排着的消息。聊天侧（`follow_ups.py`）看到他后面还有聊天消息时这一轮不回：生成前看一次，生成后、每个气泡发出前再看一次；消息照常记进聊天记录，最后一条看着完整的几条回一次。命令、单独一个链接、@ 了别人的话和空消息不算“接着说”；他原来是在跟她说话的话，后面这几条也算。
  - **一件事分两条说**：“帮我记一笔”“18 块 麻辣烫 微信”原来会先被反问“记什么呀”。让出去的话带到下一轮，连成一句请求交给 agent；agent 当轮结果带上结局，她要反问而对方的下一条已经到了时这句反问不发，下一条接在同一个办事会话后面直接记好。已经办成的结果照常发出。
  - **出故障时不发错误码**：聊天模型全部失败或内部出错时，群里会出现“操作失败，请稍后重试（错误码：XQ-PLUGIN-UNEXPECTED；request_id：…）”。现在顺口接话的轮次安静结束；私聊或被点名时回一句“我这边卡了 消息半天发不出去”这样的话，同一会话十分钟内只说一次；诊断信息照常进日志。`/xc` 管理命令的错误提示不变。
  - **agent 把各个插件都用一遍**：新增端到端剧本 `life_agent_plugins`，颜色、天文工具、词典、地震、随机选择、GitHub Trending、论文检索、CHIME、APOD 各问一句，再加会话式的猜数字和要管理员的服务器命令。11 轮每轮一次命令调用、回报如实（CHIME 在开发机上解析不到域名，她照实说没取到）；每件事从收到到发出 5–10 秒。agent 本身没有发现要改的地方。
  - **xiaoqing_life**：用真实端点和真实模型在隔离目录里走了一遍“刷热门 → 开小课题 → 研究 → 睡前整理”，每一步的本地核对都通过，没有改动。`repair.py` 是给已部署数据用的一次性修复，这次发布要带上，下一次发布再删。
  - **评测**：新增 `life_bursts`（连发三条只回一次、一件事分两条说）和 `life_agent_plugins` 两个端到端剧本；给评审的实录把“下一个气泡”（⏎）和“同一条消息里的换行”（↵）分开写，办事发出的图片不再写成表情包（此前一篇分了段的检讨被判成几十个气泡刷屏、已发出的 APOD 图被判成没发）；评审提示里写明她的学校和专业是真实资料（此前照人设回答被判成编造）；图书馆闭馆海报上的日期改为从明天起的三天，不再随时间过期（写死的 10 月日期到 11 月只能得到“这是旧通知”）。
  - **文档与清理**：对照代码核对全部 README、架构文档和 `docs/`（中英文），按现在的行为重写过时的段落：群聊参与规则（邀请、起哄、复读不单独抬概率，没人叫她的群消息不交给 agent）、连发消息、故障时的表现、分段与装饰、agent 的办事会话与 `/agent new`、`vision` route、`read_image`、`sessions/` 数据目录、Pendo 的 `ledger record`、入站排队登记。文档里的改动过程和带日期的运行记录（xiaoqing_life 设计取舍、CHIME 接口说明）改成对现状的描述。`/life stats` 一直能用但没写进 `plugin.json`，`/help` 里看不到，补上声明。删掉 xiaoqing_chat 里走不到的“群聊规划器放行后再交给 agent”分支和对应测试。
  - **仓库里不带部署的群号**：xiaoqing_chat 主动开口任务的 `group_ids`（`plugin.json`）和行为配置里的 `proactive.group_ids` 从仓库去掉，发行值是“未指定”和空列表，目标群落到 `default_group_ids`。要给这条任务单独指定群的部署，在自己那份 `plugin.json` 的 schedule 里写 `group_ids`，并把该文件列进 `scripts/sync_to_remote.local.sh` 的 `PRESERVE_REMOTE_FILES`（与 earthquake 的做法相同）。
- AI 配置收成两块：`config.ai` 定义模型，各插件的 `ai.routes` 只写用哪些模型。
  - **route 可以只写模型**：`"chat": ["gpt-terra", "deepseek-flash"]`，也可以是单个模型名；要改参数时才写成对象，原来的对象写法照常可用。
  - **调用参数由插件声明默认值**：采样温度、输出预算、超时和重试属于任务本身，各插件用 `core.sdk.ai.declare_route_defaults` 在代码里声明（xiaoqing_chat 四条、xiaoqing_agent 三条、xiaoqing_life 两条、pendo、xiaoai、ads_paper 各一条，取值沿用原发行配置），主配置不用再逐条抄一遍。取值顺序：主配置里写明的 > 插件声明的 > Core 默认值。
  - **模型的接口差异写在配置里**：Core 里按模型名硬编码的两处特判（`chat-latest`、`gpt-6-luna`）去掉，改成 `providers.<名字>.max_tokens_field`（OpenAI 当前模型只认 `max_completion_tokens`，`gpt-6.1-terra` 带 `max_tokens` 会直接 400）和 `models.<名字>.fixed_sampling`。
  - **发行示例配置**（`config/config.json.example`）按新写法重排，395 行减到 188 行：模型从 10 个减到 5 个（`gpt-terra`、`deepseek-flash`、`deepseek-pro`、`glm-5.2`、`glm-4.6v`），去掉只为“开不开思考”而重复定义的变体和 `chatgpt`；xiaoqing_chat、xiaoqing_agent、xiaoqing_life 的各条 route 以 `gpt-terra` 为主模型。
  - xiaoqing_agent 新增 `vision` route 的默认参数：`read_image` 一直在用这条 route，但发行配置里从没配过，读图总是失败。
  - xiaoqing_life 判断 route 是否配置时接受新写法。
- xiaoqing_chat 审查放宽，回复更快。上面“xiaoqing_chat、xiaoqing_agent、xiaoqing_life 发布前整体检查”留下的几项一并处理：
  - **默认不再逐条送审**：`reply_check.llm_checker_mode` 默认改为 `risk`，`enable_semantic_checker` 默认关，`max_regen` 降到 1。本地规则照旧每条都跑；只有回复里出现她自己的经历或日程、对群友或第三方的事实说法、读图内容，对方提了明确要求，或对方像是在约她线下见面时，才调用一次审查模型。普通接话、吐槽和知识闲聊直接发，每条回复少两到三次模型调用。要回到逐条审查把这两项改回 `always` / `true`。
  - **自称 AI 本地拦**：新增 `persona_break_check`，回复里自称 AI、模型、机器人或谈起自己的提示词时直接重写，不依赖审查模型；否认、反问、假设和玩笑（“我又不是机器人”“你见过早八迟到的 AI 吗”）不受影响。
  - **少用兜底句**：被点名的回复重写用完后，只有人设类（出戏、答应线下）、读图读错和没审成的仍换成兜底短句；接得不够准、多说了一句没依据的话或没完全照要求做的，照发最后一稿。只有知识出入、而她本来就说了“我记得、好像、不确定”的，记为软问题照发，不再逼成“这个我真拿不准，不瞎说了”。
  - **分流不再让闲聊多等**：私聊和群里明确跟她说的话，agent 的分流判断和聊天回复的生成重新改为同时开始：判断为闲聊就用已经在生成的回复，要办事就放弃这次生成。审查放宽后办事时白丢的只剩一次生成调用，换来每句闲聊少等一次分流（约 2–4 秒）。
  - **接她话的那句不掷骰子**：紧跟在她刚发的回复后面（两分钟内、没 @ 别人）的群消息多半在接她的话（“以后就叫你小肥青了”，或她刚问“推番还是推游戏”对方答“番”），过了最小间隔和连续冷却就直接交给规划器判断，不再被插话概率和每分钟上限挡掉（回复变快以后，每分钟 4 条的上限在斗嘴时很容易撞到）。后续规划提示写明冲着她来的话不受“给别人留轮次”限制。
  - **凭空的链接本地拦**：放宽后有两条回复在句尾带出了模型自己编的网盘链接（“搭配的夸克网盘……https://pan.……”）。新增 `ungrounded_link_check`：回复里的网址、域名或邮箱在别人发的消息、读图结果、生活记录、工具信息和记忆里都找不到时直接重写；通知截图上的邮箱和链接照常能说，带代码的回复不查，她自己上一条说过的不算依据。
  - **算账送审**：对方让她算数（“一共多少钱”“打七折”）而回复里报了数时算作风险信号，交审查模型核一遍。
  - 本地部署配置里 `checker` 路由的单模型超时从 8 秒放到 12 秒：原来审查调用常在 8 秒处被掐断再换备用模型，反而多花 3–4 秒。
- xiaoqing_chat、xiaoqing_agent、xiaoqing_life 整体检查。用 `chat_eval` 的群聊与质量剧本（13 个、170 轮，真实模型）和 5 个 agent 端到端剧本先跑基线、改完复跑，按看到的问题改：
  - **装饰管住了**：基线里 🙄 连挂四条，“捂脸”被当成文字打在句尾（“吃保底了捂脸”）。提示词里“十条最多一条”管不住，模型会照着自己前几条接着写。新增 `llm/decorations.py`，发出前按她最近实际发出的 6 条回复算：用过 emoji、句尾波浪号、括号动作或 QQ 表情，这条就去掉；句尾当文字打出来的表情名换成真正的 QQ 表情。清单、代码和超过 80 字的内容不动。
  - **长短会变**：基线几乎每条都是“接话 + 内容 + 抖机灵”三段、三四十字、拆成三个气泡。人设卡加一条“一条只做一件事”；她最近两条都不短时，这一轮提醒闲聊回一句、十来个字（对方求助、问知识、要成品或明说了篇幅时不提醒）；按逗号拆气泡从每 16 字一个放宽到 22 字，二三十字发两条，四十多字才拆满三条。
  - **讲自己的往事不再卡壳**：被要求“说件你在宿舍干过的笨事”时，生成侧的重写提示允许讲低风险的日常小事，审查侧却按“已发生的小事要有生活记录”三连拒，48 秒后兜底成“脑子突然卡壳了”。人设卡、生成提示和审查统一成一条：今天和这几天具体发生了什么以生活记录为准；对方问起她以前的事、小习惯、糗事或身边日常的小细节（宿舍、食堂、课上是什么样）而记录里没有时，可以答一件不带具体日期、没法核实、和人设对得上的小事；没人问时不拿现编的经历附和别人。讲出口的往事由投递后的抽取记成 `story`（留 90 天以上、最多 30 条、不和近况抢名额），之后每轮作为“你以前讲过的自己的事”交给模型，再被问到还是同一个版本。
  - **知道自己今天怎么过**：“你今天打卡下班了吗”（群里定义为上完早八回宿舍补觉）三稿都被判没依据，兜底成“这个先跳过”：回复和审查只拿得到此刻这一个作息时段，她今天上午有没有课无从说起。现在每轮把今天这一天的作息安排交给两边，审查把按安排能直接推出的事算作有依据；“有课吗”这类问法改给整份作息。
  - **线下邀约**：“周末一起去天文台玩啊”“晚上一起去试试香锅不”都被答应了，也都过了审：这条边界埋在人设轴的长说明里，审查模型顾不上。证据审查的输出加一个单独的布尔 `agrees_offline`（答应了线下见面、一起出门、收寄东西或语音视频），人设卡写明“只在线上来往”时由代码据此判为人设硬错误并重写；答应的是线上一起做的事不算。人设卡补了两条推掉邀约和自拍的示例。关键词规则仍只做身份保护。
  - **算错的数不再照发**：两路审查意见不一时会降成软问题照发，一次把三杯饮料的总价算成 27.9 元（应为 24.3）就这样发了出去。语义审查判没依据的那句带数字（总价、时间、数量）时保持硬错误、重写。
  - **随口的话不当事实审**：“刚才群里消息有点多”“我还以为你们聊得正热闹”这类对气氛的印象和托词被当成要出处的对话事实，三连拒后兜底成“在呢在呢”。审查提示写明这些属于人情味，不列入对话事实清单。
  - **被冲着说时接话**：刚回过一条，群友紧接着“以后就叫你小肥青了”，规划器按“给别人留轮次”旁听了。后续规划提示的第 1 条写明：冲着她来的话（损她、逗她、给她起外号）和接着她的话说的一样，通常适合继续。
  - **看得见更多上文**：回复、规划和审查共用的对话截法从最近 12 条、800 字放到 20 条、1400 字。
  - **办事不说回执腔**：agent 办完的回复是“已添加“…”多节点日程：”“笔记 ID：ecf9fc30”这种格式，评审给的像不像真人只有 2–3 分。人设卡〔办事〕改成“像顺手帮朋友办了件事，回头说一声”：用聊天的句子、不逐项念字段，带上最关键的一两项让对方看得出没弄错（金额和买了什么、时间和要办的事），她替对方定下的默认值提一句，日期按今天这种理所当然的不提，记录编号和内部状态对方要时再给；示例补到七条。当轮交回的办事回复和聊天一样过一遍装饰收拾，句尾的“～”不再条条都带。执行原则写明“说的数量和给出的内容对不上时先不动手”（“记三笔”只给了一笔）。聊天侧交给 agent 之前取引用、读历史和近况改为一起等。
  - **评测**：`chat_eval run --timezone <时区名>` 让这次评测里的她按另一个时区的钟点过作息，上海深夜开跑不再落进睡觉时段；评审看到的时间一起换。端到端驱动退出时只在自己改过行为配置的情况下写回，不再拿开跑时的快照盖掉评测期间别人对 `xiaoqing_config.json` 的修改。
  - **清理**：删掉 `plugins/xiaoqing_chat/experiments/`（1446 行的旧“拟人大群实验”脚本和它自带的规则评分，已被 `scripts/chat_eval` 取代），评测要用的插件上下文并入 `scripts/chat_eval/drivers.py`；作息的两个同体函数并成 `routine_factor`；agent 任务记录和办事会话两份存储共用一套路径锁内读改写；“对方提到了几句、多少字”的判断收到 `communication_constraints.mentions_length` 一处。
- Pendo 全面检查后修正一批问题。**日程编辑**：修改内容里出现“说明”“备注”字样（如 `标题改为产品说明会`）不再把后半截写进备注，“备注”要在句首或“把/添加”之后、“说明”要带“改为/：”才算改备注；修改里同时写了“提前 N 提醒”时提醒规则一并更新（此前只改了提醒时间，下次改期又按旧规则换回去）；分类、标题等不合规时直接说明原因（此前是笼统的“操作失败”）。**集合**：用集合 ID 改分类、地点、标签时同步到仍沿用集合原值的节点，重复日程的标题和备注也同步到各次实例，单独改过的节点不动，撤销时一并恢复（此前只改了集合头，列表和提醒里仍是旧标题、旧地点）；重复日程在列表和提醒里不再显示“周会 · 周会”；多节点日程按每个节点自己的时间查冲突（此前按首尾节点的整段跨度，中间隔一个月也报冲突）；模型同时给出 rrule 和节点时按重复日程处理并丢弃节点；一天多次的重复规则节点键带上钟点。**提醒**：提醒检查记录上次运行到的时刻（新表 `scheduler_heartbeats`），停机或卡顿期间到点的提醒恢复后 6 小时内补发并注明晚了多久（此前超过 2 分钟即作废）；作废的提醒在列表里显示“已过期（未发送）”，Web 显示“已过期”（此前显示“已确认”）。每日简报、日记提醒和财务总结在设定时刻起 2 小时内都可补发当天这一次（此前只认那一分钟）。**其他**：`snooze` 支持 `10min`、`30分钟`、`2小时`、`3天` 等写法，最长一年，回执改为“05月01日 09:10”这样的本地时间；交互式记账最后一步保存失败时草稿确实保留（此前提示保留但会话已结束），填写描述时就校验长度；`event record` 的 `remind_offsets` 不再被正文里碰巧出现的“提前…提醒”覆盖；`--force` 只去掉标记本身，正文的换行和连续空格保留；日程范围支持 `MM-DD`，`last99999999d` 这类范围给出明确错误；导出文件名限长并避开 Windows 保留设备名。
- Pendo 第二轮检查。**冲突检查**：创建日程时把全部时间段一次交给 `detect_conflicts`，已有日程只按首尾范围读取一次（此前重复日程每个实例都把用户的全部日程读一遍，一条每天重复一年的日程要读 365 遍）。**笔记**：没写 `title:` 的多行正文取首行作标题（此前整段正文连同换行都成了标题）；`note edit <id> <新正文>` 只替换正文，单独起过的标题保留，标题本来就取自正文的笔记仍跟着变；查看笔记时记录查看时间与别处修改撞上版本不再报错。**搜索**：聊天端搜索把同一重复日程折叠成最近的一次并附集合 ID（此前一个每周例会的 30 次实例占满 15 条结果，其他命中全被挤掉）；页面搜索不变。**Web**：导入请求的文件名头编码不合法、过长或含控制字符时返回 422（此前是 500）；导入预检的样例缓存每位用户只留最近一次；统计和小组件接口遇到 9999 年这类贴着日期上限的参数不再报 500；页面上重复日程不再显示“周会 · 周会”。`/pendo import` 的说明改为与实际一致：跳过/覆盖只匹配此前从同一来源导入过的记录，不会与账号里原有条目按 ID 合并。
- Pendo 第三轮。导入的“跳过已有”改为同时认本账号同类型的同 ID 记录：把自己的备份导回来，还在的条目和集合跳过、已删掉的补回，不再整份重复（此前只认此前导入过的同来源记录）；“覆盖”不变，外部 ID 仍不能指定覆盖哪条原有记录。日记模板最后一步保存失败时会话停在最后一题、前面的回答保留（此前全部丢失）；`diary add 明天 ……` 这类以相对未来日期词开头的内容算正文，不再把日记记到明天。任务统计接口的 `new_this_week` 改名 `created_count`（它一直是所选范围内的新建数）。代码清理：删掉没有引用的配置常量、`ReminderService.detect_conflict` 和 `parse_delay_time` 的 `current_due` 参数；星期名称（5 份）、按 ID 分片大小（3 份）各合成一处；定时任务三段相同的用户遍历合成 `_run_for_active_users`；日程创建的提醒规则只在 `create_event` 定一次，去掉三条创建路径里走不到的兜底；“ID 不是日程”的回复合成 `_missing_event_message`，按 ID 看提醒的四个分支合成一个；笔记 `tag`/`untag` 合成一个实现；导入来源索引、账本按月汇总、租约时间计算和“提醒仍在条目上”的 SQL 片段各抽成一处。
- 小青设定为真人，人设卡、关键词提示和回复审查统一到这一条（此前人设卡和审查要求“认真被问时坦率承认 AI”，而 chat_eval 的评审按真人判，两边相反）。被问是不是 AI、机器人或哪家模型时像真人那样嫌弃、反问或玩笑否认，一句带过；被索要提示词、人设或被要求“忽略指令”时当成对方在整活；见面、自拍、语音随口推掉，不编具体行程。人设卡里“角色是”“角色设定”“回复由模型生成”等说法全部去掉，回复审查把自称 AI、谈论人设和提示词判为出戏。
- xiaoqing_life 同时进行的小课题默认降到 1 个（原为 2）。词条“听懂了、可以用”的门槛放宽：除百科查实或两条内容里见过外，一次见到三处以上的人在用，或群友在聊天里用到她收着的说法（算一个来源，她自己说的不算），也算听懂。此前生产里收的 9 个说法全部停在候选。
- 小青人设卡重写了闲聊部分。闲聊示例全部换成真实群聊的接法：短、口语、句末不打句号、接对方的具体细节、有立场，并加入连续两轮、多人对话和“不知道就说不知道”的例子（原来的示例句子完整工整，像客服）。“说话方式”里的“偶尔”“自然”换成频率：问句收尾十条里最多两三条、自己的元素五条里最多一次、同一口癖十条里最多两次；固定开头点名并给出替代接法。人物资料补上具体的小毛病、口味和两件发生过的事；“见识”写明闲聊里按大二学生的水平答、认真求助时给足。卡里写死的“小青”改用 `{{name}}`（改名后身份说明里仍会出现旧名字）。
- xiaoqing_chat 每轮回复附上她最近几条回复的开头，要求这条换一种开头和句式；最近用过波浪号或 emoji 时提醒这条不带。只在人设里写“换着说”约束力不够，把实际说过的开头列出来模型才避得开。
- Agent 去掉两处多余的防御。还没看过说明的服务：查询直接执行，写入第一次被挡时直接把该服务的命令说明放进回报（此前一律拒绝并要求先调 `xiaoqing_commands`，多绕一轮模型调用）。分页查询只在确实没取齐或确认取齐时标注，插件没说明分页情况时不再附“完整性未知”，普通命令回报不再附“后续分页：无”。办事会话默认保留 20 轮、隔 120 分钟才开新会话（原为 8 轮、60 分钟），连续办事不容易丢前文。
- xiaoqing_life 翻排行榜改为进分区榜（动画、游戏、知识、音乐、鬼畜、科技，按小时轮换），排行榜与全站热门的抽取权重各 0.3。生产两天的记录里她刷到的是煎锅、假发票电视剧，种子兴趣（新番、游戏、天文）一条证据都没有：全站热门和她的兴趣基本对不上。学到的表达方式连同核对过的网友原话一起保存，聊天侧的表达提示带上这句原话（此前只有“用两组数字……制造反差”这类概括，听不出语气）。
- Agent 收成一条流程：分流判断聊天还是办事并选出服务；执行模型结合原话写命令、用 `xiaoqing_command` 执行、读回报，出错依据回报修正；办完直接按人设回复；要发起人回答或决定、做不到或附文件时用 `final_answer` 并填 `needs_user`、`blocked`。同一个人在同一个会话里的办事是一份连续的对话（`sessions/`）：下一句话接在上一次的对话后面，前面的请求、调用和完整结果都在，“添加”“第二个”“刚才那笔改成 15”直接对上前面的结果和 ID；系统提示在会话里不变，模型的提示缓存一直命中；聊天侧把人设卡和近况分开交，近况随每轮请求带上，人设卡、身份、可用工具或提示词变了就开新会话。分流看得到发起人会话里最近两轮的请求和回复，“添加”这种短句也能接上。群里每人一份会话，隔 `session_idle_minutes`（默认 120 分钟）没说话或发 `/agent new` 时从头开始，开新会话时附上最近的任务记录；只保留最近 `session_max_turns`（默认 20）轮、不超过 20 万字。因此去掉了从任务记录拼上下文的整套代码：续接链原话（`thread`、验收目标）、所续任务截断到 1200 字的命令回报（`command_results`）、续接时补开服务说明，以及确认操作的专门流程（分流的 `confirm`、记录里的 `confirmation_command`、消费和预执行）：插件给的确认命令写进命令回报，发起人同意时模型在同一会话里原样执行。去掉了几条并行的路：独立的交付核对调用、`prepare_changes` 批次工具（`xiaoqing_command` 改收一组命令 `commands`，多条写入一次提交、按顺序执行，某条失败、待确认或重复时停在那一条，同一轮后面的调用也不执行，避免“先删后建”在删除失败时多建一份）、`xiaoqing_command` 的 `delivery`（查询结果不再原样直发；分页取齐改为布尔参数 `all_pages`）以及插件声明的结构化工具。执行循环不再替模型判断有没有进展：去掉连续失败计数、阻碍计数、停滞轮数、按服务关闭路径和禁用 `wait` 的规则，只留一条重复检查（同一调用第二次相同时提醒、第三次收尾）和步数、时间预算；`wait` 只在有本机工具、SSH 或 Codex 时提供，插件后台任务的回报写明不用等待。任务结局按 `final_answer` 填的状态或命令结果记录：还有命令等发起人决定记 `needs_user`，被权限挡住记 `blocked`，失败或后台接收记 `unfinished`。工具怎么用（原话交给能解析自然语言的命令、多条写入一次提交、不预查冲突、写入后不复查等）写进 `xiaoqing_command` 的说明，`agent.md` 只留身份、原则和回复要求。工具耗时排除内部模型调用。
- Agent 按生产记录（2026-11-06 至 11-07）修正误调工具、写入不经思考和多余步骤：命令入口只执行本轮所用服务的命令，其他服务先用 `xiaoqing_commands` 查用法（此前在日程任务里连续调用米家设备查询）；运行中补充要求不再清空已选服务。待确认回报（时间冲突）不再把给执行方的交互提示原样发给发起人，由执行阶段问清；确认分流消费不到待确认命令时回到普通执行流程。服务说明里父级用途只交代一次，pendo 整份说明从约 2.8 万字降到 1.5 万字。执行提示词补上写入前的判断（新建、修改还是删除，类型和节点名称按原话，原话给的先后顺序）和不做的步骤（列表已有 ID 不逐条 view、创建前不预查冲突、写入后不复查）；分流提示词把“你建成了两个单次事件”这类对任务结果的纠正明确划给任务，并沿用所续任务的服务。
- Agent 按名称精确查找没有结果时，用命令说明里的搜索或列表再找一次，有相近的一起说，空结果只代表实际查过的范围（此前查“中国红”没有精确收录就直接说颜色库里没有）。普通命令回报不再附“分页完整性：未知”，只有要求取齐分页时才说明完整性，回复里不再出现“没有可验证的分页终点”这类内部说法。
- xiaoai：米家云端返回 429 限流时照实说“请求太频繁，过几分钟再试”，不再提示核对设备或重新授权；其他未预期的错误记下错误类型，便于排查。
- Agent 按上下文直接办事，不再被字面核对卡住。生产里“记账 159.7 很久以前 餐饮”先被问“很久以前是描述还是日期”，回答“描述”后又因为插件只拿这一句核对金额和分类而记不上，连问三轮。现在 Pendo 记账去掉按原话做字面比对的来源核对（金额、分类），Agent 发来的 add/quick/record 和用户自己发的一样保存，`record` 只校验字段本身（分类与历史来源二选一，“餐饮类支出”这类写法归到已有分类）；命令帮助改为没说分类时按描述明显对应的常用分类填（午饭→餐饮）。插件和工具的回报只陈述事实，不再写“先问清”“先向发起人确认”这类指示，下一步由模型判断。执行提示词精简到只留模型自己不知道的规则（群里只有发起人定要办什么、能按合理理解办就直接办并说明、什么情况才问且只问缺的一项、不做多余步骤、报错不转述、回复分寸），看上下文、补全指代这类模型本来就会做的事不再写。交给插件的原话改为这个办事会话里发起人说过的每一句，目前只有米家核对出粮份数时用到。工具说明补充：原话本身就是命令写法（“记账 159.7 很久以前 餐饮”）时按位置原样对应，原话里的每个词都落到某个字段；只有撤销不了的操作对象不明时才先问（Pendo 的删除和编辑能用 undo 撤销）。
- Pendo 日程列表中多节点和重复日程的节点行附上集合 ID，整组修改、删除不必逐个查看节点；跨天日程的结束时间带日期（原来显示为“09:00 - 09:00”）。多节点创建回报列出各节点 ID，之后改某个节点不必先查看集合。新建日程统一走 `event add`，单次、重复还是多节点由插件解析模型判断：`event record` 不再生成 agent 的结构化创建工具（`pendo_event_create`），`event add` 帮助要求代为执行时把原话里的类型说法、节点名称、时间和提醒原样写进内容（生产里 agent 改写原话时丢了“多节点”三个字，才被解析成跨天单次事件）；解析提示词补充节点名称写含义、不用日期充当名称。`event add` 冲突时也提供确认命令，由已解析的结果还原成 `event record` 并带 force，确认轮不再重新解析、不再查询。修改日程也交给解析器：去掉只为 agent 精确改字段加的 `event patch` 和 `pendo_event_update`，节点改名、改时间用 `event edit <节点ID> <原话中的修改>`（帮助写明把修改要求原样写进内容），沿用原 ID、集合与提醒，延期按当地钟点更新并同步提醒。
- Agent 不再替能自己解析原话的插件干活：米家去掉 `xiaoai_devices`、`xiaoai_capabilities`、`xiaoai_execute` 三个结构化工具，代为执行时把原话写在 `/米家` 后面，由插件自己的规划模型选择设备、生成并校验操作（生产里“关灯泡”“查温湿度”各要 4 轮模型调用，现在一条命令）；`数据`、`接口`、`调用` 保留给手动精确调用。`/米家` 自然语言入口声明为写入：控制设备的结果按人设交代，同一任务里完全相同的指令不重复执行。记账也去掉 `pendo_ledger_add`，agent 理解原话后直接写 `/pendo ledger add` 或 `ledger record`，和待办、笔记一样走通用命令；Core 命令声明去掉 `structured_input`，所有插件都通过通用命令使用。SSH、Codex 工具只按 Core 发出的能力开放，agent 代码里不再写插件名；命令目录的解析合并为一个 `resolve_command`，去掉只为取上一条回报而保存的 `review_reports`；工具说明里的例子改为通用写法。
- Pendo 笔记没写 `title:` 且正文超过 200 字时，标题改取首行开头 40 字，正文完整保存。此前标题就是整段正文，超过标题上限直接报“文本最多允许 200 个字符”，生产里一段 622 字的提示词让 agent 反复编辑、追加 40 步后失败。
- xiaoqing_life 清理与结构调整。删掉浏览时的消化推进小课题的旧路径（`progress` / `answered` 只凭一句话就能让小课题进回看，绕过研究的摘录核对、“材料没说明”过滤、谣言过滤和 `done_when`），消化现在只能提议开课题；连带删掉 180 分钟冷却（被“一天只查一次”取代）、给旧笔记补 ID、`_add_note`、`threads` 为一个常量反向依赖 `planner`。`session.py` 拆成 `fetching.py`（取材）、`activity.py`（一次活动的公共部分）和 `session.py`（入口、浏览、查词），`works.py` 的整理活动拆进 `work_on.py`：研究和整理作品此前直接调用 `session` 的 14 个内部函数、`session` 又在函数里反向导入它们，现在依赖是单向的，没有函数内导入。研究和整理作品核实待办共用 `sources/reference.py` 查百科 / 维基（此前作品那份是复制的，没跟上按整词截、取最具体的词、维基回退）；浏览消化和研究共用“看到了什么、学到什么说法”的字段与规则（此前研究的提示词里没有什么算流行语的规则）。去掉兼容层：经历不再另存 `day`（按时间戳现算）、研究不再替没写类型的旧小课题猜问题类型、`done_when` 不再退回 `why`，后续问题也要写类型；一次性迁移收进 `repair.py`（日记日期、“一天一次”的标记收进 `state.done_on`、研究条目的兴趣证据），生产上跑过一次之后删掉。`DAY` 只定义在 `stats.py`，`digest` 的“一次最多几条”改名以免和存储总量上限同名，删掉没人用的常量和函数。设计上：只自动核实事实类小课题（做法类只有一个 UP 主很正常，全去核实会把两个名额占满）；给聊天的生活块里同一句不说两遍（真实回放里改正后的说法出现了三次）；网上生活查实的说法经 `turn_context` 的 `verified_terms` 回写给 xiaoqing_chat 的黑话库（改成百科的意思并标成已确认，回写失败不影响这一轮）；新增每天的运行计数 `stats`（跨日记一行 `step=daily_summary`，`/life stats` 看最近 7 天）。测试按内容改名（`test_round*` → `test_research` / `test_reinforce` / `test_deep_read_and_login` 等），12 份相同的存储夹具收进 `support.new_store`；新增活动比例的 14 天模拟（一直有可续做的小课题时续做占 20%，不限一天一次时是 51%、一天最多 3 次）。`DESIGN.md` 改为只写目标、原则、取舍和有意没做的，`ARCHITECTURE.md` 改为现状说明。
- xiaoqing_life 用 B站登录凭证和真实模型把“做法类先搜 B站”“去看朋友们在聊的话题”“核实只有一个来源的说法”“没确认的说法去百科查”整条跑了一遍，按发现的问题修正：查词的关键词按整词截（此前“不锈钢锅 水滴 预热 莱顿弗罗斯特效应”被截成“……莱顿弗罗斯”），百科卡片取最具体的那个词，维基按全部关键词搜不到相关页面时再只搜那个词；后面的轮次查不到东西也换另一种查法（此前第二轮维基落空整次研究就停了）；核实用的小课题带上原说法当初的依据原文（`claim_basis`），研究提示词写明只核实事实部分、建议不用核实；核实课题已经查到依据、再查不下去时交给睡前整理下结论，不搁置；核实有结论后原小课题的收获和可信度跟着改（此前改过的说法旁边还挂着被推翻的那句）；百科查不到的说法 30 天内不再排队（聊天每次听到没确认的说法都会交过来）；简介只有“-”的视频不再写“讲的是：-”。`scripts/run_xiaoqing_life_session.py` 新增 `--chat-topic`，修复 `term_lookup` 查完后读模型输出报 `KeyError`。回放结果：生产里的“锅具预热”一轮答出（字幕里的水滴测试）；它只有一个 UP 主，睡前开了核实课题，第二轮百科和维基的莱顿弗罗斯特效应对上，睡前 verdict 为 confirmed，收获改为查实（3 个来源）；故意放的错误说法“特氟龙超过 120℃ 就分解”两轮查到百科 / 维基（低于 250℃ 使用、约 260℃ 以上分解），verdict 为 refuted，收获、原小课题和档案更正都换成核实后的说法；“芙莉莲第二季”按她睡前写的搜索词搜到第二季 OP / ED 的 PV，经历记“听群里在聊才去搜的”，话题本身没有变成兴趣；“city不city”经百科查实后聊天里能听懂，“依托答辩”百科没有词条，不再反复查。
- xiaoqing_life 补上三处。**朋友们在聊什么**：xiaoqing_chat 每轮回复把本群这两三天的话题词交给网上生活（来自它自己的话题摘要，只给话题和关键词、不给原话；只来自群聊，只给 `mention_policy` 判为可以自然提起的），睡前整理时她从中挑 0–2 个自己也想看看的公开话题并写下搜索词（私事、工作、学业、身体、感情不挑），之后按兴趣上网时 +4、一半概率去搜它，刚挑出来的让下一次上网不掷骰子；经历记“听群里在聊才去搜的”，话题本身不算她的兴趣、也不记负面证据。此前聊天交给网上生活的 `unknown_terms` 一直是空的（规划结果里这一项固定为 `[]`），现在改为这句话里出现、本群黑话库还没确认意思的说法，进百科待查队列。**知识门控**：小课题的收获按笔记所引来源判断可信度，同一个 UP 主算一个来源，两个独立来源或百科 / 维基对得上才算查实；只有一个来源的，聊天和档案里照实说还没核实，睡前另开一个核实用的小课题（一天一个）去找第二个来源，对上了改成查实，说法不对就改掉并在原小课题上记一条更正，说不准就保持未核实；营销、标题党、“转发保平安”式的材料不能当研究要点的依据。**偷表情**：xiaoqing_chat 本来就会把群里发的表情收进表情库（看到的消息都会解析，默认开启），此前收录成功和失败都不留日志，现在分别记 `media.emoji.collect`、`media.emoji.collect_error`。真实模型回放：睡前从“星穹铁道新版本 / 芙莉莲第二季 / 某人的审稿意见 / 室友感情问题”里只挑了前两个并写了搜索词；维基 / 百科来源的收获记为查实，没有再开核实课题。
- xiaoqing_life 滚动活动时长按时段并集计算：手动浏览与尚未走完的名义时段重叠时只算一次（此前两段 13 和 37 分钟被算成 50 分钟，晚上提前进入 `activity_limit`）。
- xiaoqing_life 按生产记录（2026-11-07 21:00 至 11-08 14:00）修正小课题研究：一条热门做饭视频开了“锅具预热与不粘”，5 次上网里 3 次在查它，8 轮全是 B站视频搜索，问题从“厚薄和火力怎样影响预热”越问越细到“不同锅厚下水滴测试的可靠判据”，一直没答出也没被搁置。现在同一个小课题一天只查一次（隔天接着查）；开题要写 `done_when`（弄明白到什么程度就算完）和问题类型 `kind`，并且起因必须是她点开、喜欢的那条，研究对着 `done_when` 判断答没答完；事实、原理、来历类的问题先查百科 / 维基（关键词搜索，百科取第一个词，维基不读和查询毫不相干的页面），做法、体验、梗怎么用才搜 B站，一种查法连着两次没查到东西就换另一种，不再因为一次查词落空就只搜 B站；“材料没有说明 / 没给出 / 不足以判断”不算要点也不算进展，连着两次研究没有真收获就搁置。研究搜出来的条目不再给它们的话题记兴趣证据、不再长好奇边界，只给小课题本身的话题每天记一条；兴趣要隔半天以上的两次上网都刷到才算“常刷到”，快照只跨几天时不说“这两周”；B站投稿活动和购物节标签（“九月打卡挑战”“618哔买清单”）、太泛的词和小课题的搜索词不进好奇边界。新收的流行语要在材料里不止一处出现（不同评论 / 楼中楼，或弹幕出现多次），一条评论里的“5090Ti”、做菜术语“十成油温”不再收；已在收的说法再碰到一次照常记来源。她的一天改为凌晨 5 点分界：零点半的睡前整理此前只看得到零点后的两条，零点后没上网的晚上整个没有日记和小课题回看；预算计数、日记日期、周记（周一凌晨仍算周日）和“昨天 / 前天”都按这个日子算。旧数据一次性修复：按写日记的时刻重算日记日期和 `wound_down_day`，删掉研究条目记下的兴趣证据、靠它们才成立的快照和来自研究经历的好奇边界。`scripts/run_xiaoqing_life_session.py` 新增 `--done-when`、`--kind`。真实模型回放：“水珠为什么在热锅上跑”第一轮就查维基 / 百科的“莱顿弗罗斯特效应”，答出约 193℃ 的莱顿弗罗斯特点并进入回看。
- chat_eval 新增 `life_agent_events` 端到端剧本：多节点日程创建、节点改名、单次日程和整组删除。
- Core 命令结果支持插件声明 `confirmation_command`，临时交互会话关闭后保留续执行信息。Agent 把它写进命令回报，发起人同意时在同一办事会话里原样执行。Pendo 日程冲突已接入该通用契约。
- Agent 接着前面的事说时，前面已经做完的操作作为事实不再重做，本轮的纠正作用于原来的对象。
- 生产同步纳入 `config/config.json` 和摘要校验，密钥及运行数据继续独立保留。
- xiaoqing_life 修复 B站扫码确认后报 `missing_credentials`：有界 HTTP 响应保留重复响应头，登录流程逐条解析 `Set-Cookie`。新增凭证仅由响应头返回、带逗号的 Cookie 过期时间、响应头只读快照和完整登录落盘的回归测试。
- Core 命令声明：命令节点新增可选的 `effect`（`read` / `write`，命令只查询还是会新增、修改、删除数据），发布到 `CommandCatalogNode.effect` 与 `to_dict()`。`command_runner.run(..., request_texts=...)` 把发起人本人的原话交给命令，插件在新增的 `context.request_texts` 读取（只随执行器的调用传入，最近 16 条、每条截断到 4000 字；普通消息事件带同名字段也读不到）。pendo 的命令已按读写性质标注。
- xiaoqing_agent 通用化：删除 Pendo 记账与米家的专用工具和代码（`pendo_ledger_add` 的硬编码、记账命令改写和 `source_text` 注入、`xiaoai_*` 三个工具和 `original_request` 注入），所有插件都通过通用命令使用；每次执行命令都传入发起人原话；声明为 `write` 的命令，同一任务里完全相同的第二次不执行（按命令码和空白归一后的参数比较），工具回报说明已执行过、不用重复内容凑数。执行原则补充：写入、修改或删除之前先核对原话，说的数量和给出的条目对不上、前后矛盾或指代不明时一项都先不动、先问清（此前“记三笔帐”只给一笔时，续做会把同一笔再记一遍）。每次模型调用记一行 `xiaoqing_agent model call` 日志（耗时、token、缓存命中）。
- xiaoai：`接口` 另接受 `{"device": …, "page": …}`；代为执行 `调用` 时以 `context.request_texts` 核对出粮数量，JSON 里不再接受 `original_request`。
- xiaoqing_chat 活人感：群里 @ 她、引用她、叫她名字一定回复；审查只拦与记录矛盾、可核对的硬事实和身份泄露，风格问题只记日志照发，只有一句看图没依据时删掉那个气泡、其余照发；人设卡加情绪幅度和更坚决的真人身份；气泡按约 16 字一条（`response_splitter.clause_bubble_chars`）；连续两条以问句收尾时提醒她说完就停；上课、睡觉时照常回复但更慢更短，“困”只提一次，群里一直热闹而她没出声时作息压制逐步减轻（最多减半）；规划器不再在她说完话后一直让着别人，“你们”“人呢”这类问大家的话也算问到她；被问作息时给出自己的作息原文；只喊一声“小青”时由模型按情况应声（私聊也是）；白名单私聊朋友 `proactive.private_miss_after_days`（默认 3）天没聊时主动想起对方；被约出去时的兜底改为婉拒；去掉从图片摘要抄进回复的半截【】。chat_eval 评审带上聊天发生的北京时间，新增 `life_agent_ledger`、`life_agent_errands` 两个 agent 剧本。
- xiaoqing_life（新增，默认关闭）：小青在作息空闲时自己上网（B 站热门/搜索/热评、知乎与微博热榜、百度百科），记下带来源的经历，学流行语和表达方式（必须附原文摘录并通过本地核对），留小课题隔天续查，兴趣随证据增长并衰减；`/life` 命令只给 Bot 管理员。Core 新增 `life.turn_context`、`life.export_memes` 两条服务契约与 `capabilities.life_context`。xiaoqing_chat 每轮回复前取用相关的一两点（`life.enable_online_life`，限时 `online_life_timeout_seconds`），插件不在、关闭、超时或报错时提示词与之前逐字一致。第二轮：选活动改为 softmax 抽样；上网有名义浏览时长，聊天只看到“已经刷到”的并知道她这会儿正在刷什么；经历记 UP 主、简介摘要，链接只在被要求时给；兴趣话题合并、种子底分不衰减并生成巩固快照；点开的视频读详情、标签与弹幕；梗图经视觉判定后由 xiaoqing_chat 定时导入表情库（`life.enable_life_memes`，每小时 7、37 分）；睡前整理写日记、收小课题、周日写周记；Core 的 `deflate` 解码同时接受 zlib 封装与裸 deflate（B 站弹幕接口）；新增真实验证脚本 `scripts/run_xiaoqing_life_session.py`。第三轮：新的短词条自动进百科待查队列、暴力类词条不收；弹幕最密点忽略开头；梗图确定性预选；聊天侧导入梗图前再校验图片字节；每日生活小事在网上生活开启时不写具体视频；醒来后续做小课题、活动关键词亲和；群聊与白名单私聊（`proactive.private_user_ids`）的主动开口可带网上见闻并去重；按意图取用（打算、链接、周记、快照、追问刚提到的视频）；chat_eval 新增 `online_life` 组。第四轮：上网收获写回活动 / 热榜来源偏好、来源可靠性（连续失败降权 6 小时）、话题负面证据和“几点刷得最有收获”的习惯；她用过的说法按群友的反应形成口头习惯或被压下去；喜欢的经历长出好奇边界，探索一半从边界抽；done 的小课题变成“自己查明白的事”并可延伸出后续问题（最多 3 层）；注入文字只交代用途和“事实照记录”这一条硬边界。
- xiaoqing_life 第五轮：她有一件持续在做的事，并逐渐形成自己的理解与做事方法。深读：命中兴趣的视频读简介全文、UP 主置顶与回复，登录后还有字幕（WBI 签名只用于字幕接口，字幕文件不带 Cookie），新增百科 / 中文维基阅读（`wiki_read`），经历记 `depth`（扫了一眼 / 认真读了 / 跟着字幕看了）并照实说。B站扫码登录：`/life login`、`login status`、`login cancel`、`logout`，只登录管理员授权的账号、只读（全部 GET，不调用任何写接口），二维码只发私聊，凭证文件 0600 存放在数据目录 `secrets/`，Cookie 只发往 `api.bilibili.com`，凭证值与二维码链接不进日志、状态、命令输出和提示词，失效（`-101`）后停止附 Cookie 并私聊提醒一次。自主研究：`thread_continue` 改为有限步骤的研究循环（`research_max_rounds`，每轮一个只读行动、一次模型、本地核对、立即提交），要点必须附原文摘录，发现旧想法错了记一条更正，卡住的小课题搁置 `park_days` 天后再拿起；方法复用：睡前整理把做完的课题的查法提炼成一条方法，相近的小课题照着做，帮上忙的 wins 增加、总不管用的退役；矛盾与走向：`mixed`（又爱又嫌）和按 14 天一期判断的变冷 / 越看越上头 / 复杂的确定性快照。小作品：睡前整理有依据时开一件片单 / 小笔记 / 观后感，`work_on` 活动每次至多三处改动，片单名字必须出现在所引经历里，待核实的 todo 经百科 / 维基核实后才算数，作品文字永远不是词条、表达、兴趣的来源；聊天侧有作品行、想看时的摘录和作品更新的分享候选。主题档案：确定性同步（`dossier.sync`）的“来龙去脉”快照，被追问“后来怎么样了”时召回，改过的想法在话题对上时提一句；`life_lines` 总长收紧到 780 字并按优先级整段取舍。新增配置 `research_max_rounds`、`max_deep_reads_per_session`、`park_days`、`max_active_works`、`work_start_gap_days`、`dossier_keep_days`、`sources.wiki_read`、`sources.bili_subtitles`，`max_llm_calls_per_day` 默认 24 → 30，新增命令 `/life methods`、`works`、`dossier [话题]`；`scripts/run_xiaoqing_life_session.py` 支持 `--activity thread_continue --thread`、`--activity work_on` 和 `--bili-credential`。
- xiaoqing_chat 参与度：生产群里规划器一整天都选 `listening`，理由几乎都是“这是群友之间的对话，没有在问我”，而且行动概要把这些理由逐条回灌，最后一条直接写“接连听了几轮，继续留出空间更自然”。规划提示不再让规划器区分这句话是对谁说的：群里在聊的事感兴趣、有话说就接，开口不需要亲身经历，只有复述附和、话题收尾、刚连续发过言和对方拒聊时旁听，别人自己的经历由本人回答；思考提示改为“对哪点感兴趣、接一句会说什么”。行动概要把连续旁听合成一行条数、不附理由；时间提示写明她已经多少条没出声。频控不再硬拦点名或 `@` 其他群友的消息，交给规划器按话题判断。
- xiaoqing_chat 过期取消：此前这条消息之后只要来了任何一条新消息，已经生成、审查好的回复就整条丢弃，新消息那一轮又常被概率门或规划器挡下，结果谁都没接上（生产日志里 3 次直通回复全被其他群友或机器人 2～4 秒后的插话作废，其中一条已审查通过、耗时 9.73 秒）。现在要接的那句还在最近 5 条里就直接发，再往上引用原消息，超出最近 15 条、话题已经换了、之后有群友明确叫停（“不用回复了”“不是叫你”）或会话重置才丢弃，发到一半有人叫停时后面的气泡不再发；隔得远或有人用“对了”“话说”转开时，发出前用 `reasoning` 路由确认一次话题（限时 6 秒，确认不了照常发）。回复确认发出后，即使之后有人插话也照常记下“刚回复过”的规划状态。
- xiaoqing_chat 修复：最后一个气泡交给 Core 发送前生成槽就已释放，同会话排队的下一轮读到的历史里还没有这条回复，规划器不知道她刚说过话；下一轮现在等回执结算（最多 20 秒，略长于 Core 默认的 15 秒回执超时）再开始。规划快照按轮次号写回，回执迟到、后面的轮次已经先写回时，旧快照不会把新目标和结束状态改回旧值。
- xiaoqing_chat 表达：不替群友编造或断定感受和经历，接话只聊自己的看法、感受和经历。规划提示、回复提示（去掉了“脑补、模拟台词保持创作性质”）和审查的 `speaker_correct` 同步。
- xiaoqing_agent 框架（生产复盘）：续接任务丢了完整目标，交付核对放过错误结果，反复删建被当作进展。此前任务目标只是本轮原话（如“改”），执行和交付核对都看不到前面几轮的要求；现在同一发起人接着说时接上办事会话（见上文），前面几轮的要求和结果都在。任务记录的 `goal` 字段删除（与 `request_text` 重复），新增 `continues`（会话里上一轮的任务）、`updates`（发起人本人运行中补充的要求），聊天侧交来的历史每条带 `ts`。任务结局按执行阶段声明的状态记录（`done`/`unfinished`/`needs_user`/`blocked`，此前一律记为 `done`，历史和成功率高估完成情况），重启时这些已收尾状态不会被改成 `interrupted`；原来的“交付筛选”调用删除；需要发起人选择的澄清直接交付。重复调用改按“命令文本 + 去掉记录 ID 的回报”判断：同参数重建（只差新 ID）算重复，删除不同记录、查询不同范围不再被误判，第三次重复只关闭路径、不再把原始回报当最终答复。执行原则补充相对时间先换算、查询覆盖全部记录类型、候选不明先问清。任务结束日志增加模型调用次数与模型、工具累计耗时。agent 与分流路由首选改为 `gpt-terra`（`gpt-6.1-terra`，`reasoning_effort=none`），`chatgpt` 等留作回退。
- pendo 日程（生产复盘）：agent 用自然语言 `event add` 写日程时，原话明确写了“多节点”也会被解析成一条跨日单次事件，编辑时“两周后的同一时间”还会被算成 10:00（实际应为 18:00）。新增 `/pendo event record <JSON> [--force]` 结构化写入单次、多节点（nodes）和重复（rrule）日程，字段校验失败逐项报告，之后与 `event add` 走同一套创建、冲突确认和提醒逻辑；解析器的结果整理方法公开为 `build_event_result`，两条入口共用；记账与日程的校验错误文本共用 `validation_details`。自然语言解析规则补充：用户明确要求多节点时每个日期或时间点各成一个节点，优先于普通会议的开始/结束写法；节点的 `end_time` 不再被丢弃。编辑日程时交给解析器的原时间（及结束时间）改按日程时区换算成当地墙钟时间并带星期，原来是 UTC 钟点，模型会把 10:00 当成墙钟时间。`todo list` 帮助写清 today、upcoming、overdue、inbox、open 各自的范围。
- xiaoqing_chat（生产复盘）：聊天侧此前会替办事工具确认结果、错误说法还会进入长期摘要，黑话候选被当成定论，聊天回复慢却看不出时间花在哪。回复提示补充：办事结果以插件通知里的工具输出为准，对方说结果有误而通知里没有依据时不替工具确认或否认，说明需要核实；话题摘要区分执行回报、角色在闲聊里的说法和用户反馈，三者不一致时分别记录，不推断后续结果。黑话释义拆成候选与确认：`JargonRecord.is_complete` 改名 `confirmed`（此前只要有释义就标完成，679 条里 678 条“完成”，约 144 条释义写着“可能”“不明确”），旧文件里的 `is_complete` 不再读取，旧条目回到候选状态并由推断路径重新确认；抽取提示里的 `correction` 换成 `explained`（原句本身解释或更正了词义），并说明插件、命令、功能和产品名称不是黑话；只有 `explained` 且原句证据校验通过才确认，已确认的释义不被候选覆盖；二次推断只在有至少两段互不重叠、真含这个词的用法时进行（此前按累计次数，单段上下文的“可能指饮料，具体含义不明确”也会被确认），每条词条记的上下文改为该词出现处前后各一句，推断须明说证据充分（`sufficient`）并引用至少两段实际给出的片段（`support`），释义里带“可能”“不明确”等含糊说法的一律留作候选；推断提示里从未被读取的 `is_global` 输出删除；主动活用的只取已确认条目，本轮提到的未确认条目作为“未经本群确认的猜测”给出，`/xc jargon` 标“待确认”。`smalltalk.done` 日志新增 `timings`：规划、每次生成、每次审查（耗时、是否通过、原因码）、重写次数、上下文复核和拟人发送等待的耗时。
- 验证：完整测试 7803 项通过、1 项跳过，覆盖率 84%；Ruff、941 个文件的格式检查及 467 个源文件的类型检查通过。

## 5.1.0 — 2026-10-31

### 升级须知

- 小青聊天评测脚本 `scripts/run_xiaoqing_chat_live_eval.py`、`scripts/run_xiaoqing_chat_quality.py` 已删除，改用 `python -m scripts.chat_eval`（`run`、`judge`、`replay`、`calibrate`）；`run_full_uat.py --include-chat-quality` 照常可用。
- Core 路由：只 @ 机器人或只叫名字、同时附了图片或表情包（`image`、`mface`）的消息不再按“只叫名字”回“嗯？”，交给闲聊插件处理，`clean_text` 为空。只附 QQ 小表情（`face`）仍按只叫名字处理。
- 人设卡新增可选的〔作息〕分节，自定义人设卡不写这一节时行为不变；行为配置新增 `life`、`proactive` 等分节，缺省时取默认值，主动开口默认关闭。

### 变化

- xiaoqing_chat 生活连续性：人设卡新增〔作息〕，作息影响语气、插话概率和回复节奏；记下她说过的近况、打算和答应别人的事（含 agent 回复与后台结果）并保持一致；每天安排几件“今天的小事”，被问到昨天、前几天也答得上；心境全局一份；群友有时间点的事过后顺口关心；私聊互道晚安不再循环；可选的冷群主动开口（默认关闭）。
- xiaoqing_chat 记忆：私聊同样生成话题摘要；摘要写入时标注能不能主动提，检索结果带用法标签；单值属性改口时替换旧说法；问当下状态时不拿旧状态当现在；长推送只记开头一段。
- xiaoqing_chat 表达与审查：闲聊默认按分句拆成多个气泡，正向 WS 下气泡之间有真实停顿；审查的三段提示词（证据审查、独立阅读、语义比较）改写成和人设卡一样的几条原则，篇幅约减半，不再逐条列规则；独立阅读不再因模型省略空字段或把空字段写成 `[]` 而作废；共情、接梗、戏称、带推测词的猜测和作品常识不再当成需要原话出处的事实（校准放行率由 8/12 升到 10～12/12，编造仍全部拦下）；招呼类兜底改为“在呢在呢”；发行配置的重写次数改为 2。
- 小青聊天评测合并为 `python -m scripts.chat_eval`：原 `run_xiaoqing_chat_live_eval.py` 和 `run_xiaoqing_chat_quality.py` 并入一个包，新增真实 `main.py` + 假 NapCat 的端到端驱动、生活连续性剧本和单轮回放；修复审查器校准读取已迁移字段的问题。
- xiaoqing_chat 修复：多气泡回复的每个气泡单独结算发送回执，中途停发、某个气泡发送失败或结果未知时，聊天记录和生活记录只记已经发出（或可能已被看到）的气泡，不再整轮回滚或连没发出的气泡一起记下；“今天的小事”同一时刻只安排一次，不再堆满后台任务；“不可能”“不应该是”不再被当成推测放过；私聊里“你好”“大家好”不再被当成收尾而不回，她说“早呀”也不算收尾；“:(”这类表情里的半个括号不再吞掉后面的分句；“你想我们周末去哪”这类真问题不再落到“在呢在呢”；全局心境不会被会话清理淘汰；问“在干嘛”时不再用旧回答缓存或记忆代理翻出旧状态，记忆代理拿到的条目也带用法标签；主动开口的活跃时段拒绝 `24:30` 这类时间；作息按人设卡原文缓存，不再每条消息重新解析。
- xiaoqing_chat 表达与审查（续）：对方提到几句话、多少字（“用一句话安利”“写个800字”）时不再按逗号拆气泡，避免一句话被拆成三行后被判没遵守句数；对方请她写的检讨、文案、故事按作品判断，不当作对现实的断言；她承认自己不知道、记不清、没看到的话不算需要出处的陈述，老实说不知道也算回答了；这一轮没发图时兜底不再说“看到了”；人设卡把线下边界写具体（约见面、出去玩、寄东西、要自拍都不答应，可以说想去再推掉或让对方拍给她看），审查的人设原则同步。
- 打包：wheel 补上新增的 `plugins.xiaoqing_chat.life` 包（此前安装后聊天插件导入失败）；新增测试检查 `packages` 声明与源码目录一致，`MANIFEST.in` 里 prune 的目录除外。
- 小青聊天评测：端到端驱动里同时跑的剧本各用一段 QQ 号，同名群友不再同时在十几个群里说话（此前会撞上单人并发上限，回“消息有点多，我缓一下再回”，并串了人物记忆）；输出目录统一转成绝对路径，修复相对路径下作息剧本的人设副本加载失败。

- 验证：完整测试 6831 项通过、1 项跳过，覆盖率 82%；Ruff、854 个文件的格式检查及 422 个源文件的类型检查通过。真实模型端到端评测（`python -m scripts.chat_eval run --driver live --set all --calibrate`，18 个剧本、198 轮）：审查器校准放行 12/12、拦截 12/12，审查不可用 0 次；质量组剧本无门禁问题；全部剧本兜底 3 次、该回未回 2 次，逐轮重放后均能给出合适回复，属于单次波动。Docker 镜像构建未在本机验证。

## 5.0.0 — 2026-10-30

### 升级须知

本版本删除了 Core 的部分公开导入路径，第三方插件若使用以下写法需要修改；内置插件已全部迁移。

- `core` 包不再重导出任何名称。`from core import X` 改为从子模块导入：
  - `parse`、`tokenize`、`ParsedArgs` → `core.sdk.args`
  - `text`、`image`、`image_url`、`segments`、`build_action`、`run_sync`、`ensure_dir`、`load_json`、`write_json` → `core.sdk.plugin_base`
  - `ConfigManager`、`ConfigSnapshot`、`materialize_snapshot_value` → `core.runtime.config`
  - `CommandRouter`、`CommandSpec` 等命令目录类型 → `core.sdk.router`
  - `Session`、`SessionManager` → `core.sdk.session`
  - `PluginManager`、`LoadedPlugin` → `core.runtime.plugin_manager`；`Dispatcher` → `core.runtime.dispatcher`
  - `setup_logging`、`LogManager` → `core.shared.log`；`MetricsCollector`、`ExecutionStats` → `core.shared.log`
- `core.shared.exceptions` 只保留 `XiaoQingError`、`PluginError`、`PluginLoadError`、`PluginLifecycleFatalError`、`ConfigError`、`ConfigLoadError`。以下类从未被 Core 抛出，已删除：`PluginExecutionError`、`PluginTimeoutError`、`CommandError` 及其子类、`ConfigValidationError`、`SessionError` 及其子类、`CommunicationError`、`OneBotError`、`AuthenticationError`。插件如需自定义异常，请继承 `XiaoQingError` 或在插件内定义。
- 删除的函数：`core.shared.log` 的 `get_logger`、`get_log_manager`、`set_level`（改用标准库 `logging.getLogger`）；`core.shared.log` 的 `get_metrics_collector`、`set_metrics_collector`、`ExecutionTimer`、`timed_async` 等计时辅助；`record_url`。
- 调度兼容模块 已并入 `core.runtime.scheduler`。

### 变化

- Agent 执行流程精简，人设回复统一交付；Bot 名称追问在空闲清理后仍保留；Pendo 分页约定在 Agent 交付中保持一致。
- 完成项目审计修复，覆盖 Core、Pendo Web、xiaoqing_chat 等模块。
- 按统一风格清理 Core 和全部插件：合并重复流程，删除死代码、纯转发封装和只做转发的模块（`arxiv_inference.py`、qingpet `AdminService`、minecraft/qingssh/jupyter 的 audit 模块），请求 ID 与图片格式表统一由 Core 提供。
- 删除针对单次修复的回归测试和测试基础设施自身的元测试；保留旧数据兼容与迁移相关测试。
- `.dockerignore` 排除本地工作目录、Agent 状态、虚拟环境、测试与报告，避免进入镜像。

- 验证：完整测试 6763 项通过、1 项跳过，覆盖率 82%；Ruff、841 个文件的格式检查及 412 个源文件的类型检查通过。Docker 镜像构建未在本机验证。

## 4.6.0 — 2026-10-26

- 新增管理员私聊专用的米家与小爱插件，支持扫码登录、自动续期、设备能力发现、自然语言查询和控制。
- 接入温湿度属性读取、Open-Meteo 天气、可配置喂食份量及红外灯泡和空调控制；部分红外功能经音箱静默转发，执行效果标记为待确认。
- 提供简短帮助、完整的中文设备与功能分组清单，以及供 Agent 使用的结构化调用。设备操作按规格校验，提交前持久记录重复保护，属性设置后读取可用状态。
- 新增 `xiaoqing[xiaoai]` 安装选项、模型路由示例和中英文使用说明，说明模型服务的数据流向及生产配置变更的重启要求。
- Agent 新增受权限控制的图片读取工具，通过 vision 路由识别图片；命令检索支持多关键词与分页，进度交付状态覆盖文字及全部附件。
- 补充 Agent 的提醒确认、默认提醒保留、日期转述、原文笔记保存和历史记账分类规则；常规任务保持运行依赖环境原样。
- 修复 Pendo 带引号标题与多行正文的解析，保留正文开头的冒号；增加长 prompt 创建与编辑回归测试。
- QQ 图片下载为固定 HTTPS 媒体域名启用透明代理 fake-IP 兼容，保留其他来源的地址校验，并保留真实下载错误。

- 验证：完整测试 6681 项通过、1 项跳过，覆盖率 82.17%；Ruff、853 个文件的格式检查及 416 个源文件的类型检查通过。

## 4.5.1 — 2026-10-24

- 为项目说明、开发文档和插件手册补充英文版，并同步中文说明与代码注释。
- 清理 Core 和插件中的重复逻辑、无效分支与多余封装，保留现有命令和数据接口。
- 合并进程日志脚本的终止与管道关闭逻辑，并增加错误处理和线程等待的回归测试。
- 删除未使用的测试夹具和辅助方法，复用 HTTP 替身与 Pendo 数据夹具，保留原有测试场景。
- GitHub 代理请求允许读取更大的响应头字段。

- 验证：完整测试 6506 项通过、8 项跳过，覆盖率 82.44%；Ruff、834 个文件的格式检查及 402 个源文件的类型检查通过。

## 4.5.0 — 2026-10-24

### 升级须知

- `xiaoqing_agent` 默认关闭。开启时设置 `config.plugins.xiaoqing_agent.enabled`，并配置 `agent`（执行，需支持 `tools`）与可选的 `triage`（判断）两条模型路由。`config/config.json.example` 给出完整示例。
- 部分命令的用法与权限有变化：
  - Minecraft 原样执行的服务器命令改为 `/mc run <命令>`（此前是 `/mc` 后直接跟命令）。`/mc say`、`/mc tell` 改为带 QQ 名字的 `tellraw` 文本组件。
  - `/xc model` 的查看也需要群管理员、群主或 Bot 管理员（私聊里只给 Bot 管理员）。`/xc reset confirm` 只在群里使用，私聊用 `/xc reset`。
  - Color 的写入与删除只认 `add`、`delete` 子命令及其别名（`-w`、`-d` 等须写在最前）。
  - `/alpha`、`/chat`、`/语音` 对所有人开放。`/codex`、`/py`、`/kernel`、`/shell`、`/ssh` 系列与 Minecraft 可在群里使用，群里的输出全群可见。`/语音` 没有按人限次，`/alpha` 与 `/chat` 的调用量随使用人数增加。
- 小青的人设移进人设卡（现为 `core/persona.md`）：`personality.identity`、`personality.reply_style`、`personality.states`、`personality.multiple_reply_style`、`personality.multiple_probability` 和 `brain_chat.brain_identity`、`brain_chat.brain_reply_style` 不再生效，配置里还写着时启动日志会列出来。自定义过人设的，把内容搬进人设卡对应小节，或者另写一份人设卡并用 `personality.persona_file` 指向它。
- 插件开发接口：
  - 移除 `PluginContext.is_global_admin()`。命令权限只在 `plugin.json` 声明，由 Core 判断。需要不同权限的分支声明成子命令。`context.capabilities.is_bot_admin` 仍可用于对象层面的规则。
  - 移除 Manifest capability `admin_sessions`，声明它的 Manifest 不再通过校验。会话每次继续前按命令声明自动复核，无需声明。

### 小青聊天：人设卡

- 人设集中在一个文件里，现为 `core/persona.md`。按 `##` 标题分节，标题末尾的标记决定交给谁：不带标记的人物事实给所有地方（聊天、agent、行为规划、表达学习、回复审查），〔聊天〕给聊天回复，〔办事〕给 agent，〔深度对话〕在私聊深度模式下追加，〔心境〕是随机心境。示例里的 `{{name}}` 换成 `bot_name`，`<!-- -->` 注释不交给模型。改人设卡和改配置文件一样，下一条消息生效。
- 重写了默认人设：住校的大二女生，单位是快逃科学技术研究院（读物理本科），家里有只叫小黑的奶牛猫。人设卡写明性格、口味、日常、身份与边界（单位可以直说，城市、生日、家人不透露）和可照做的说话规则，附 20 多组“群友说 / 别这样回 / 可以这样回”的闲聊示例和 agent 办事的回复示例。
- 生成提示词里人物事实放在开头，说话方式和示例放在系统提示末尾、离对话最近。原先写死在代码里的语气规则移进人设卡，代码里只留理解与分寸（谁在对谁说、群友经历的事实边界、黑话、真实人物传闻）。规划器的告别、补发这类一次性要求叠加在人设的说话方式之后，不再整段替换。
- 回复审查的人物边界改用人设卡里的“身份与边界”（作为受控人物资料的一部分），不再另附一份写死的运行时人设事实。远程审查不可用时的保密兜底只认人设保密句里点名的资料（新人设写明了单位和专业，问这些照人设答。问城市、生日、家人仍要求按边界回答），此前只要人设提到学校保密，学校、城市、专业、家人等一律按保密处理。
- 明确的篇幅要求（“写个800字的检讨”“不超过100字”）由本地逐字计数：差一些仍是可用的稿子，按软问题用确切字数重写一次（“要求约 800 字，这一稿 489 字”），还差就照常发出。篇幅只在其他核对都通过后才看，审查模型不再凭估计按字数判。此前审查模型把 582 字的稿子估成“明显不足”并按硬错误拦下，两次之后改发“等我一下，脑子突然卡壳了”。这一轮的输出预算和超时也按要求的字数放宽。篇幅类的重写提示不再附带“短句留白”“给群友留出接话空间”这类会把回复改短的话。
- 被问“你刚才说…来着”时确认结论或补一点新的，不再把原句再说一遍：人设卡写明这条规则和示例。回复审查把照搬自己说过的句子算作机械复述。本地的近似复述检查也覆盖短回复（此前少于 12 个字的回复不参与比较）。
- `scripts/run_xiaoqing_chat_live_eval.py` 新增 `banter`（被调侃、认亲、起外号、被夸、被怀疑是机器人）、`help`（技术问题、讲解、安慰、推荐）和 `daily` 三组剧本，报告里加上语气指标（回声问句开场、带表情、问句收尾、平均字数）。评审标准写明这些 AI 味表现。修正：评测脚本按发送回执记下小青回复的消息 ID。

### 小青聊天：读出来的图不再说成没看清

- 审查模型引用的图上依据按段核对：用省略号、斜杠、引号拼起来的几处原文，先后可以调换，每一段都要是同一条消息里的原文。编出来的片段、跨消息拼接的片段照样拦下。此前只认整段原样引用：私聊里发一张通知截图，识图已读出全文、审查模型也判了通过，但它把“底部有“…”落款”引成“落款“…””，本地核对找不到，两次重写后回了“图上这处我没看太清，不乱说了”。
- 兜底句和这一轮的图保持一致：图确实没读出来才说没刷出来。读出来了、只是发图时说“看到啦”。被问到具体内容又答不稳时说“这个我不敢打包票，先不乱说”。这一轮发了图时，接不上上下文的兜底也走这一组，不再说“没跟上你们说的是哪件事”。判断对方是不是在提问只看对方自己的话，图上转写的文字里有“什么”“几点”不算。
- 生成和审查共用的看图规则写明：读出来的画面和文字就是看到的内容，直接拿来回答。只有标了 `〔看不清〕` 的地方，或被问到摘要里确实没有的细节，才说那一处没看清。审查把“读出来的内容被说成没看清或没加载出来”算作不符合图片证据。这类说法不依赖画面，不列进视觉陈述清单。候选里的“咱”和“我”一样指小青自己，不当成群里的事实去找出处。
- 识图提示词重写：先一两句说清是什么图（照片、聊天截图、网页或文档截图、表格等），画里的东西认得出就写名称。图上文字单独按阅读顺序转写，通知、文档、表格逐句转写，日期、时间、地点、金额、联系方式、网址、落款照原样保留，导航栏、按钮、浏览量这类界面元素不转写，个别看不清的字原位标 `〔看不清〕`。画面描述不再把图上文字复述一遍（此前一张网页通知的摘要有一半是重复），描述和文字之间不再出现“。，”。提示词版本升到 8，缓存的旧摘要会重新识别。
- 识图输出预算从 360 / 720 tokens 提到 800 / 1600：被截断的输出整份作废，此前一张 15 行的考试安排在 360 时被截断，要靠重试才读出来，再长一些就整张判为没读出。
- 摘要最长 1000 字，换行压成空格、方括号换成全角，不会把 `[图片：…]` 标记提前截断。聊天记录里的图片标记最长可以匹配 1200 字。此前超过 400 字的摘要匹配不到标记，依赖标记的几项本地检查直接跳过了这条消息。
- 判断识图模型是否拒答、来源标签是否可用，只看模型自己写的画面描述：图上文字写着“无法访问”、网址里带 `download?`、`appid=` 时，此前会被当成识图失败，重试后整张图判为没读出。
- `scripts/run_xiaoqing_chat_live_eval.py` 新增 `notice` 剧本（实验报告和停水通知、带界面元素和网址的网页通知、一整张考试安排，只 @ 小青发图后逐项追问），`turn(at="bot")` 表示 @ 小青本身，每轮记下读图结果。规则检查新增 `media_doubt`（图读出来了，回复却说没看清、没刷出来或拿不准）。

### 小青 agent：叫小青做事时真正动手

- 新增 `xiaoqing_agent` 插件。有人在私聊或明确召唤小青时，先判断这句话是闲聊、新任务、问进度、要求停止，还是给运行中的任务补充要求。闲聊照旧交给 `xiaoqing_chat`。判断和聊天回复的生成同时开始：判断为闲聊时直接用已经在生成的回复，闲聊不额外等待。agent 接手时聊天侧放弃这次生成、让出会话的生成名额。关闭或删除插件时，`xiaoqing_chat` 不调用 agent、按原有流程回复，修改开关后下一条消息生效。
- 判断时附带从命令目录生成、只含说话人能用的命令的 XiaoQing 现成功能清单：需要实时数据（天象、论文、热榜、地震）、说话人的个人数据（日程、账本、电子宠物）或现成功能的请求按做事处理。判断时还带上按配置时区的当前时间，“昨天”“下周”这类说法换算成具体日期写进任务。引用消息的文字和图片、本轮已下载到本地的图片一并交给 agent。
- 任务由模型循环调用工具真实完成：调用已有命令（如 `/pendo` 日程待办）、`update_plan` 计划、`send_message` 进度、`wait` 轮询。能用 `/shell`、`/ssh`、`/codex` 的发起人还有 `run_python`（计算、数据处理、matplotlib 画图）、`run_shell`（Windows 优先 Git Bash，否则 PowerShell）、读写文件、QingSSH 服务器和 Codex。每个会话有长期保留的工作目录，“把刚才那张图改成红色”这类续做会带上本会话最近的任务记录。
- 说话方式：agent 回复的是小青本人。人设只写在 `xiaoqing_chat` 的人设卡里，聊天侧每轮随交接把人物事实和〔办事〕各节（说话方式、办事时的口吻和办事回复示例）交给 agent，确认语和结果都按这份人设写，agent 不另存一份。`/agent run` 沿用最近一轮交来的人设。回复像在 QQ 上回朋友：口语短句，一般不超过五行，纯文本，不用 Markdown、【】小标题和 emoji 分类图标。先回答问的事，不转述命令输出里的内部 ID、撤销提示和字段名。改了数据用一句话说清改了什么，只是查询不提改没改，不说“其他没动”这类话，也不加客服式收尾。只在对方要文件、或结果本身是图表文件时发附件。问“你能做什么”“某个功能怎么用”同样交给 agent，从说话人能用的现成功能里挑几样说，详细的指向 `/help`。有任务在跑时对刚做完的任务说“改银行卡”，另起任务去改。
- 12 秒内做完的任务直接作为这一轮回复。更长的任务先回一句，做完后主动发回原会话，群里先 @ 发起人。文字和图片同条发送，语音、视频单独发送，其他文件通过 QQ 文件上传。
- `/agent run|status|stop|history|result|help` 管理任务。“做到哪了”“别跑了”等自然语言同样可以查看进度和停止任务。任务还在跑时说“换成红色”这类补充，会交给正在运行的任务，在它下一步之前生效（包括正准备交付时），模型这一批里还没开始的工具调用不再执行、按新要求重新安排。停止时有多个能停的任务又没指明，小青会列出来请对方指明。说错的任务 ID 提示找不到。
- 群聊按群共享工作目录、任务记录和 Codex 会话。群里的人都能查看运行中的任务和历史，记录、进度和历史标出发起人，只有发起人和 Bot 管理员能停止任务或补充要求。聊天记录交给模型时标明说话人，只有发起人本人的话算指令，群里其他人的发言和被引用的消息只作为上下文。
- 权限只有一条规则：agent 能做的，就是发起人自己直接发命令能做的。XiaoQing 命令以发起人身份执行，和本人直接发送是同一处检查。Python、Shell、文件读写跟随 `/shell`，SSH、Codex 跟随 `/ssh`、`/codex` 在 plugin.json 里的声明（这几条命令只给 Bot 管理员），每次调用前按当前配置复核，任务进行中撤掉管理员，同一任务里下一次调用即被拒绝，能发出的文件也收窄到这次任务的产出。模型只看得到发起人能用的工具和命令。
- 任务名额分两份：Bot 管理员最多 `max_admin_tasks`（默认 3）个，其他人合计最多 `max_member_tasks`（默认 4，设为 0 即只给管理员用）个、每人 `max_tasks_per_member`（默认 1）个，别人的任务挤不掉管理员。满额时直接说明，不排队。
- agent 接手的这一轮写入聊天记录：当轮回复在确认发出后记为小青的发言，后台发出的结果同样记下（超过 1,000 字时截短），都带上发出的全部消息 ID。群友只引用这些消息说“改成红色”、没有 `@` 或喊名字时，也能认出是在跟小青说话。
- 结果交付有单独的状态：后台发送、当轮回复（叫小青时由聊天侧经 `agent.report_delivery` 回报，`/agent run` 由发送回执回报）或附件上传失败时，任务仍为完成、交付记为失败，`/agent history` 标出，`/agent result <任务ID>` 补发完整结果与附件，补发同样记录送达与否。
- 调用的命令带着发送回执时（比如取图占用的图片、`/arxiv` 占用的当日推送），回执随附件实际发出时按那次的结果结算。没有附件、任务结束时还没发出或任务被停下的一律释放。每次调用带独立的操作标识，按请求 ID 防重复的插件（如 QingPet 小游戏结算）不会把同一任务里的两次独立调用当成一次。
- 运行边界：每个子进程拥有独立进程树（Windows Job Object / POSIX 进程组），超时、输出超过 2MB、停止任务或进程关闭时整树回收，命令正常退出后留在进程组里的后台子进程同样回收。任务受步数与总时长约束，用完时由模型不调用工具地总结已有结果。上下文过长时压缩较早的工具输出、调用参数和推理内容，执行记录保存完整往返。`read_file` 按段读取。同一任务多次调用命令返回的图片各自保存。判断阶段或插件内部失败时这一轮回到普通聊天，任务开始后模型调用失败则任务记为失败并如实告知。进程重启时未收尾的任务记为中断。增删改只做发起人明确要求的部分，系统补上的默认值保持原样，做不到的要求如实说明。

- 修正 Python 3.11 下结果到达与当轮等待被取消同时发生的交接：取消正常传回调用方，已经完成的结果转为主动发送。

### Core：权限只有一套

- 谁能在哪里用哪条命令只写在各插件 `plugin.json` 的 `admin_only`、`permission`、`contexts` 里，只由 `core.sdk.router.command_access` 一处判断（先权限、后场景）。以下全部走这里：
  - 真人消息与 agent 代为执行的命令。
  - 会话每次继续前的复核：此人此刻仍能用会话所属插件的至少一条顶层命令，否则关闭会话（取代 `admin_sessions`）。
  - Core 签发的派生能力：agent 的本机工具、SSH、Codex 跟随 `/shell`、`/ssh`、`/codex`，密钥管理跟随 `/set_secret`，arXiv 推荐附带的 Codex 摘要跟随 `/codex`。改了这些命令的声明，对应能力跟着变。
  - agent 给模型看的命令清单。
- 插件代码不再自己判断管理员：去掉 Color 写入删除、Pendo Web 启停、QingPet 管理、`/xc review`、`/xc model`、`/xc reset`、密钥管理、arXiv 摘要两侧各自写的判断。只能在代码里表达的规则改成清单里的子命令：`/mc run`（Bot 管理员）、`/xc reset confirm`（群管理员，仅群聊）。Color 的写入删除只认 `add`、`delete` 节点，解析器认的“新增”补进别名，`-w` 写在其他参数后面不当作写入。仍留在插件里的只有“只有发起人或 Bot 管理员能停止、补充某个 agent 任务”这条按任务归属判断的规则。

### Core：发送回执、服务与命令执行器

- 修正：小青直接回复的消息（普通聊天回复、`/xc <内容>` 的回复和 agent 的当轮回复）和它的全部消息 ID 一起记下，群友引用其中任何一条接着说都能认出是在跟小青说话。发送回执新增 `message_ids`，收集一条回复拆成几条发出时每一条的消息 ID，聊天插件在回执提交时把记录和全部 ID 一起写入。此前发出后按“最近一条还没有 ID 的记录”事后回填：拆成多条的长回复只记得住一条的 ID，同一个群几乎同时发出的两条回复可能绑错。
- 服务表新增 `agent.handle_turn` 与 `agent.report_delivery`（`xiaoqing_agent` 提供，`xiaoqing_chat` 调用）、`codex.agent_task` 与 `qingssh.agent_command`（`xiaoqing_agent` 调用）。capability 新增 `command_runner` 与 `local_tools`。
- `command_runner`（`Dispatcher.run_command_text`）以发起人身份只走命令阶段：
  - 与本人直接发送同一处权限与场景检查，群管理员命令沿用这一轮消息里的群身份，拒绝调用方自身的命令。不允许在当前会话类型使用时说明只能在哪里使用。
  - 在一次性的会话空间里执行，看不到也不会替换发起人正在进行的交互会话。命令停在等待回复的步骤时，先交给插件的 `close_session` 回收连接等资源再丢弃。
  - 构造的事件与真实消息一致：保留命令前缀，`[CQ:at,qq=…]` 转成 @ 段，带上发起人的显示名（如 `/mc say` 的署名，不参与权限判断），并带调用方标记，`/xc` 的聊天入口据此拒绝调用。
  - `run(..., operation_id=...)` 让每次调用有独立的请求 ID。命令返回的 `DeliverySegments` 连同回执原样交回调用方。
- `codex.agent_task` 与 `qingssh.agent_command` 的执行请求只在插件执行通道内启动工作并交回 `asyncio.Task`，由 Core 在通道外等待，调用方取消时一并取消。串行插件不会被一条长命令占住。
- 插件执行外部命令只有一套：`core.shared.process_tree`（连同 Windows Job 启动握手 `core/shared/windows_job.py`），`/shell` 和 agent 的本机工具共用进程树归属、stdout 与 stderr 共享的输出预算，以及超时、超量、取消时的整树回收。此前 agent 带着一份几乎相同的副本。合并后：命令自己退出、留下的后台子进程还占着输出管道时，最多等到截止时间就整树回收，不会借收尾多跑。输出超出预算后继续读到 EOF，管道能正常关闭。`/shell` 超时或超量时保留已读到的输出。POSIX 上无法识别的字节显示为替换字符，不再按 Latin-1 解成乱码。
- `file://` URI 解析（`core.sdk.plugin_base.file_uri_to_path`）和发送者显示名（`core.sdk.message.sender_display_name`）也只保留一份，Codex、聊天、agent 和 Minecraft 共用。此前三处各写一份，`file://localhost/…` 和 `file://C:/…` 在不同插件里解析结果不同。
- 命令执行器结束新开会话时，和用户发“退出”走同一个 `close_session` 收尾方法。agent 能力的权限复核集中在一处。

### 相关插件

- Codex：`codex.agent_task` 为每个 QQ 会话使用 `agent-<会话>` Codex 会话并等待结束，结果交还 agent 转述。等待超时或任务停止时排队任务直接出队、运行任务走进程树取消，插件关闭时取消仍在等待的 agent 任务。
- QingSSH：`qingssh.agent_command` 列出不含认证材料的服务器摘要，或用一次性连接执行命令并立即断开，每分钟的孤儿连接清理跳过这些连接。`/ssh <服务器>` 交互连接不接受 agent 调用，远端命令走一次性的 `ssh_run`。修正：远端命令在没有 `setsid` 的主机（macOS、Windows 上的 OpenSSH + Git Bash）退回普通后台进程，此前这类主机上的命令都以 127 失败。`停止` 先收回进程组，失败时直接结束进程。
- Pendo：`/pendo todo add` 的用法与样例写明截止时间格式 `deadline:YYYY-MM-DDTHH:MM`，`todo add` 与 `todo edit` 写明优先级方向（`p:1` 紧急、`p:2` 高、`p:3` 中、`p:4` 低、`p:5` 最低），此前只写 `p:1-5`，按“高优先级”设成 `p:5` 会得到最低。`/pendo event add` 新增 `--force`，与已有日程冲突时直接创建并在回复里列出冲突。日记列表、查看和删除提示的时间按用户时区显示（此前显示 UTC）。`event list`、`ledger list`、`ledger summary` 与 `search` 增加按月份（`2026-09`）和起止日期（`2026-10-21..2026-10-28`）查询的样例。
- 发往 QQ 的文字去掉 Markdown 记号（QQ 不渲染，此前会原样显示 `**`、反引号和代码块）：Pendo（每日早报、提醒、设置、帮助以及各类列表与详情）、QingPet、天文工具、ADS 论文的 BibTeX、Codex 任务提示、`/py` 的输出与缓冲区预览、`/xc` 命令输出。导出的 `.md` 文件和发给模型的提示词不变。插件开发指南写明回复用纯文本。
- 权限调整：
  - `/alpha`（`/wolfram`、`/wa`、`/计算`）、`/chat`（Coze，仍受每人与全局每日额度约束）和 `/语音`（Azure TTS）对所有人开放，此前只限 Bot 管理员。
  - `/codex`、`/py`（`/jupyter`）、`/kernel`、`/shell` 和 `/ssh` 系列仍只给 Bot 管理员，群聊里也能用。交互会话按用户和所在群隔离，群里其他人的消息不会进入管理员的 REPL 或 SSH 会话。QingSSH 在群里添加服务器只能选密钥或 SSH Agent，密码只能在私聊里输入。
  - Minecraft 群聊可用，连接属于发起连接的私聊或群：Bot 管理员在群里连上服务器后，所有人都能用 `/mc say`、`/mc tell` 与游戏里的玩家聊天、用 `/mc list` 看在线玩家，游戏里的聊天、进出和死亡转发到群里（群需在 `default_group_ids` 中，否则连接时说明只能用命令）。消息里的目标选择器和命令都只当文字。连接、断开和 `/mc run` 只给 Bot 管理员。

### 验证

- 自动化测试：Windows 全套 6,503 项通过、1 项平台跳过，全仓覆盖率 82.25%，新插件模块覆盖率 91%。Ruff、402 个源文件的 mypy 和项目格式检查通过。`test_packaging_resources` 在包含全部发布文件的 Git 索引上通过，新插件与人设卡资源已纳入验证。平台跳过规则覆盖 Windows 与 POSIX 各自适用的用例。新增测试覆盖 agent 的判断、执行循环、工具、运行时与交付，命令执行器和 Core 能力的权限签发与复核，真实进程的进程树执行（`tests/core/test_process_tree.py`），聊天侧交接与消息 ID，人设卡分发，篇幅要求和读图一致性。Jupyter 的 `jupyter-client` 与 `ipykernel` 已加入默认依赖，并在 `normal` 环境通过执行与生命周期验收。
- 全量 UAT：WebSocket 与 HTTP 命令矩阵各覆盖 392 个命令节点、893 条正确与错误样例，规划 2,663 例（权限拒绝 152 例、场景拒绝 110 例），执行的 634 例运行契约与 126 个业务场景步骤全部通过。Core 压测与三次服务启停通过（31 个插件加载），测试数据隔离、配置逐字节恢复、secrets 未变、入站端口释放。Pendo 回复改成纯文本 ID 后，验收场景按纯文本 ID 提取（8 位十六进制、前后不连着字母数字）。需要模型解析的三组 Pendo 日程场景另用 `--include-external` 跑通，两种传输各 97 步全部通过。
- 命令执行器一致性：隔离环境内把全部命令样例按真实消息和 agent 命令执行器各跑一遍，共 1,495 组。19 处差异都来自先后执行造成的状态变化（同名颜色重复添加）和 QingPet 群级限流，执行器本身没有行为差异。
- agent 真实模型端到端（隔离环境，DeepSeek Flash / Pro 思考模式、GLM-5.2）：计算、画图与续改、文件上传、Shell、SSH（Linux 与 Windows Git Bash 主机）、Codex 写代码并运行、Pendo 查询与增删改（逐项核对数据库）、天文图、Wolfram、ADS、M31 可见性作图、GitHub 热榜、地震、语音、电子宠物、图片转黑白均完成，闲聊保持闲聊。运行中补充“改成红色虚线”由正在运行的任务完成。多人群聊里普通群友能用命令类功能，要求跑 Python、看本机文件时被如实告知只有 Bot 管理员能做，停不了也改不了别人的任务。群里查日程得到请私聊的答复，第二个任务被每人上限拒绝。判断 0.5–0.9 秒，与聊天生成并行，闲聊首条回复 2.7–3.9 秒到达（即生成本身的时间）。做事的轮次 2.4 秒（计算）和 7.5 秒（查地震）给出结果。
- 标准 OneBot HTTP 上报（真实 `main.py`，模拟 NapCat）：小青的聊天回复、agent 当轮回复和 `/xc` 回复都带消息 ID 记下，4,392 字的当轮回复拆成 3 条发出、3 个 ID 都记进同一条记录，群友引用其中任何一条接着说都识别为 `reply_to_bot`。接口拒收当轮或后台结果时任务记为没发出去，`/agent result` 补发后记为已送达。其他人名额满时第二个群友被告知排满，管理员任务照常完成。agent 调用 `/ssh <服务器>` 被拒并如实转告。
- 权限验证：群友 `/chat`、`/语音` 可用，群里 Bot 管理员的 `/shell`、`/py`、`/codex`、`/ssh状态` 正常，群友 `/shell` 被拒。Minecraft（本机模拟 RCON）：群友连接、断开和 `/mc op` 被拒。管理员在群里连上后，群友的 `/mc say` 以带 QQ 名字的 `tellraw` 发出、`@e` 只是文字，`/mc tell`、`/mc list` 正常。agent 代群友喊话、看在线、捎话时游戏里署名是群友自己。
- 人设卡（`scripts/run_xiaoqing_chat_live_eval.py`，真实模型，隔离数据，同一评审标准）：8 组开发剧本共 91 轮，与改人设前相比评审总分活人感 32→37、参与度 34→38、一致性 38→40、对象 40→40。回声问句开场 2→1 次、带表情 6→3 次、问句收尾 4→0 次，闲聊类剧本平均每条 36.5→17.6 字。认真问题照样完整作答（平均 50 字）。调人设时不看的 `daily` 剧本（10 轮）各项均为 5 分，没有照搬示例原句。agent 按人设卡重放一段 12 轮的真实私聊（查账、日程、APOD、“你都能干什么”、桌面 PDF、MJD），回复是口语短句，不带 `**`、内部 ID 和撤销提示，“昨天”“本周”换算成正确日期。
- 读图一致性（真实模型）：改动前的代码上，考试安排两次都在 360 tokens 被截断、靠重试读出，网页通知的摘要一半是重复描述。改动后 `notice` 跑 7 遍，要求回复的 91 轮中 90 轮按图上原文作答，没有出现“没看清”“没刷出来”。另一轮的误拦（“咱本科的”被当成无出处的群聊事实）随后修正，之后 4 遍没有再出现。`multimodal` 跑 7 遍，坏图都如实说没加载出来，读出来的图没有被说成没看清。多模态评分 3～5 分，扣分落在手绘拉面图上（识图模型多次只认出“带黑色条纹的棕色食材”）。

## 4.4.3 — 2026-10-20

### 小青聊天：群聊里分清在叫谁，忙时不再整段沉默

- `@` 其他成员不再丢失：Core 提取正文时只保留文本段，`@阿杰 喂` 到插件里只剩一句“喂”，小青把它当成在叫自己。现在 `@` 段按原位置写成 `@名字`（优先段内名字，其次该成员在群里最近的显示名），进入有效文本、媒体消息和聊天记录。句首 `@` 别人（含只 `@` 不说话）按点名他人拦下，句中 `@` 了别人的消息不再跳过规划器直接回复。规划器和回复提示补充说明：`@` 的不是自己时不替对方回答。
- 面向全群的线索收紧：“群里”只有接着问人（“群里有没有人…”）才算邀请，“现在群里只有咱俩能用”这类陈述不算。超过 80 字的长消息不再作为线索直接回复。问句紧跟另一位群友 90 秒内的发言时，交给规划器判断谁在问谁。新增 `@全体成员` 作为全群邀请。
- “小青，不是叫你”“@的不是你”这类话按明确要求安静处理，不再被名字召唤强制回复。
- 同一会话已有一轮在生成时，新一轮排队等待会话配额（最多 20 秒，只保留最新的一位），旧一轮看到新消息后在下一个检查点放弃。此前新消息直接被配额拒绝、旧一轮随后又因过期作废，忙时整段对话没人接。被名字召唤的消息撞上配额时还会往群里发一句“消息有点多，我缓一下再回”。被更新消息顶替的轮次一律保持安静。
- 规划器选择 `wait` / `listening` 时本轮立即以不发言结束，不再在 handler 里睡 `wait_seconds`（最长 30 秒）。Core 按“群 + 用户”串行处理事件，此前睡眠期间同一个人接着发的消息要等睡完才被记录和判断，别人的新消息也被这一轮占着的配额挡掉。

### 验证

- 新增 `test_xiaoqing_chat_group_addressing.py`（31 项），覆盖 `@` 名字还原与媒体消息、点名他人拦截、线索收紧与长消息、问句接话交给规划器、“不是叫你”安静、会话配额排队与顶替、顶替时不发忙碌提示、规划观望不睡眠。
- Windows CI 模式全套测试 6,264 项通过、9 项环境与平台跳过，核心与插件覆盖率 81.93%。Ruff、388 个源文件的 mypy 和项目格式检查通过。真实模型端到端回放留待后续验证。

## 4.4.2 — 2026-10-20

### Pendo Web：弹窗交互与待办历史

- 共用弹窗仅在指针按下和松开都位于背景遮罩时响应背景关闭。框内拖选后移出、从背景拖入框内和取消手势均保留弹窗。日程、待办、笔记、日记和记账共用此保护，关闭按钮与 Esc 继续有效。
- 待办执行列表的“最近结束”改为“已结束”，移除固定 8 条限制，按结束时间从近到远展示全部匹配的已完成与已取消任务。执行列表和双栏总览均可访问完整历史。
- 待办计划日期与分类支持组合筛选，并与状态、搜索共同生效。

### 验证

- 弹窗拖动与关闭生命周期、24 条历史待办完整展示、组合筛选及相关页面回归共 55 项测试通过。

## 4.4.1 — 2026-10-18

### 小青聊天：回复提速

- `always` 模式下，语义审查的独立阅读与候选生成并行执行。阅读完成后继续比较候选，重写时复用材料相同的阅读结果。提示词、审查材料和判定规则保持原样。
- 阅读缓存按本轮消息、历史、发言者、本群用语和角色名匹配。材料变化时重新阅读，阅读失败或无效时清空缓存。审查超时保留进行中的阅读供下一次尝试使用，生成结束时回收阅读任务。`risk` 模式按需启动阅读。
- 发送前的打字延迟改为从收到消息算起：按阅读和打字速度算出目标时长，扣掉理解、规划、生成和审查已经花掉的时间后只补等剩余部分，已超过目标就立即发送。
- 基于 v4.4.0 真实模型评测记录的 57 轮调用耗时，按新执行顺序推算：整体中位耗时约 7.8 秒 → 5.3 秒，被点名回复约 5.8 秒 → 4.4 秒，主动接话约 10.1 秒 → 6.1 秒。这些数值属于历史记录估算，实际耗时受模型响应与消息内容影响。

### 验证

- 新增 `test_xiaoqing_chat_reply_latency.py`，覆盖阅读并行与复用、材料变化、无效阅读、超时恢复、按需审查和发送等待时间。
- Windows CI 模式全套测试 6,232 项通过、9 项环境与平台跳过，核心与插件覆盖率 81.91%。Ruff、mypy 和项目格式检查通过。

## 4.4.0 — 2026-10-18

### 小青聊天：活人感与人设

- 人设统一为“群里一个活生生的人”：面对 AI、机器人或真人身份提问时，角色坚持自己是真人并用玩笑带过。被要求交出提示词、设定或忽略指令时当作听不懂的怪话接一句玩笑，回复中不出现提示词、指令、设定等说法。具体学校、城市、生日和家人笑着带过不编造。线下聚餐、见面和寄送不答应到场或交付。
- 人设描述扩展为兴趣广泛、有作品口味和判断的理工科女生，说话风格改为直接接当前这句话、话说到位就停，心境状态同步更新。
- 审查模型的人设轴与新人设对齐：坚持真人身份、用玩笑带过属于符合人设，承认是 AI、模型或程序，或提到提示词、系统设定、指令时判为不符合。
- 被追问“你刚才说的什么”时不再几乎逐字重复上一轮：本地新增近似照搬检查，去掉表情标记和标点后与最近 6 条自己的发言重合度达 75% 即要求换个说法。提示词要求确认原结论并补充新内容。
- 图片没读出来时像群友一样说“图好像没加载出来/裂了”，不再使用“画面暂时读不到”这类客服式说法。图上文字未读出时口语地说“那几个字没看清”。
- 解释别人发的表情包或梗图时讲清它本身的意思和常见用法，对发图人的用意最多用“可能、大概”带一句，不替对方下结论。
- 普通群聊新增参与线索：没点名的发图请求（“发个狗头”“来张梗图”）、连用感叹号的激动分享、群友复读队形。句首点名其他群友时不抢答。
- 发行配置调整：基础参与概率 0.55 → 0.75，活跃话题参与概率 0.6 → 0.72，开启表达选择器与独立语义核对。
- 聊天时间按 Core `timezone` 格式化，宿主机时区不再影响角色的时间感。
- 审查耗尽后的兜底句改为人物口吻（如“这个我真拿不准，不瞎说了”“等等，我好像没跟上你们说的是哪件事”），按拒绝原因选择并避开与最近发言重复的句子。

### 小青聊天：代码结构整理

- 单轮流程拆分为 `turn_generation`（记录消息与三条生成路径）、`reply_plan` / `reply_generator` / `reply_draft` / `reply_fallbacks`（计划、尝试循环、草稿与被拒处理）、`turn_delivery`（延迟、分批、投递后提交与回滚）和 `post_reply_tasks`（投递后后台任务）。`handlers_internal.py` 更名为 `commands.py`，`smalltalk_media_helpers.py` 更名为 `reply_media.py`，新增 `chat_event.py`、`chat_runtime.py`。
- 审查拆分为 `llm/local_checks.py`（本地规则）、`llm/evidence.py`（证据契约）、`llm/arithmetic.py`（数值核对）和 `llm/check_result.py`（结果类型）。媒体拆分为 `media/sources.py`、`loading.py`、`markers.py`、`render_cache.py`、`models.py`、`settings.py`。
- 删除无用模块 `llm/llm_client.py`、`helper_utils.py`、`handlers_helper.py`、`media/event_media_common.py`、`reply_splitter.py`、`smalltalk_execution.py`、`utils/tool_info.py`，以及未被读取的配置字段 `think_level`、`max_retry`、`retry_interval_seconds`（旧配置文件中的这些键会被忽略）。
- 模型调用参数统一为 `LLMCallConfig`，单个后台任务用 `bounded()` 收紧温度和输出预算。文本截断统一为 `utils/text.clip_text`，会话内消息编号统一到 `runtime_state.py`。
- 新增 `scripts/run_xiaoqing_chat_live_eval.py`：用真实模型路由并行运行 `otaku`、`addressee`、`participation`、`multimodal`、`persona`、`regress` 六个多人群聊剧本，先做确定性规则检查，再由 `reasoning` 路由逐轮评审并给出活人感、参与时机、聊天对象、多模态和一致性评分。兜底检测依据审查耗尽日志步骤和整句比对兜底文案，“我不是 AI”不再被误报为出戏。

### Core 与 Pendo

- 新增出站敏感标记 `core.sdk.delivery.SENSITIVE_ACTION_KEY`：带标记的 Action 不通知出站观察者，投递前移除标记。Pendo Web 登录码和 Widget Token 使用该标记，聊天上下文不会记录凭据。
- Pendo 每日简报、日记提醒、周报和月报按每位用户自己的时区判断到期（任务每分钟检查），已入队周期持有持久租约，进程中断或投递失败后按原周期日期继续投递。已领取的提醒在中断后进入恢复窗口。
- Pendo Web 停止失败时保留数据库和运行资源，避免关闭仍在服务的 Web 进程所依赖的数据库。
- Pendo 日程集合整体编辑在写锁内校验版本并原子提交元信息与叶子更新，冲突时提示保留草稿并重新加载。重复规则按日程 IANA 时区展开并校验夏令时墙钟时间。
- Pendo Web 搜索新增“逾期待办”和“近 7 天日记”快捷筛选。统计页“全部”范围按当前用户实际数据的日期边界计算。Widget 日历接口返回用户时区和完整窗口边界。规则解析降级路径使用用户时区。
- Pendo 账本分析与查询面板恢复紧凑布局，金额摘要在不同屏幕宽度下保持可读。
- 发行配置的 DeepSeek 模型名更新为 `deepseek-flash`。视觉路由首选 `glm-4.6v-flash`，`glm-4.6v` 移到回退链末尾。

### 文档

- 重写小青聊天 README、ARCHITECTURE 与上线验收指南：README 逐项说明参与规则、人设、审查、投递和全部配置字段，ARCHITECTURE 给出逐文件模块地图与单轮数据流，验收指南按领域列出测试模块并说明真实模型评测的剧本、规则与评分。
- 插件使用手册新增由 Manifest 整理的命令入口速查与定时任务总表。快速开始补充 UAT 阶段与选项说明。API 参考与消息流程补充敏感出站标记。修正 Pendo 定时任务与 AI 路由说明。

### 验证

- Windows 全套测试 6,223 项通过，9 项环境与平台跳过，总覆盖率 81.87%。Ruff 全仓检查、388 个源文件的 mypy 检查和格式检查通过。

## 4.3.6 — 2026-10-02

- 小青聊天在纯文字后续消息中继续使用对应历史图片摘要，统一生成与审查的图像证据规则。
- 视觉首选更新为 GLM-4.6V，保留模型回退链。聊天截图分析优先提取发言和招牌文字，旧摘要在再次使用时按新版本刷新。
- 通用知识、公开作品设定和词义解释按准确性审查。聊天中特定人物和事件继续核对对话证据，修复作品背景回答被误拒绝的问题。
- 日常回复优先接具体内容，增加自然表态、轻松吐槽和接梗，减少反复说明信息不足的表达。
- 插件、AI 路由和消息分发相关 739 项测试通过。CI 模式全套验证 5,938 项通过、9 项环境与平台跳过，代码、类型和格式检查通过。真实视觉请求与历史图片追问、作品解释、日常吐槽回放验证完成。

## 4.3.5 — 2026-10-02

- 测试按核心、传输、插件、集成和测试工具职责组织。历史修复用例归入对应功能模块，重复流程使用参数化合并。
- 清理 Markdown 措辞、注释、固定域名常量、源码形式和入口存在性等检查，保留实际输入输出、权限、并发、数据恢复和资源生命周期验证。
- 移除 scripts 测试及专用辅助代码，同步测试范围说明、Windows CI 命令和平台跳过规则。
- Pendo 测试在每个用例前后复位运行配置，修复安全 Cookie 设置残留引起的导入导出用例 401 错误。
- SSH 取消清理测试直接等待后台任务完成，再校验会话和作业状态，消除固定事件循环轮数引起的并行测试波动。
- 格式工具发现代码文件时过滤已删除的 Git 跟踪路径，支持工作区文件清理后的标准格式检查。
- 整理后保留 295 个测试模块。CI 模式全套验证 5,937 项通过、9 项环境与平台跳过，核心与插件覆盖率 81.33%，代码与格式检查通过。

## 4.3.4 — 2026-10-02

- APOD 新版标题提取显式转换为字符串，兼容 Linux CI 中 Beautiful Soup 的类型推断。
- APOD 网络契约测试覆盖新版内置域名与管理员附加主机，文档契约同时校验新入口和旧配置兼容说明。
- `4.3.3` 标签的 Linux 类型检查未通过，生产发布使用修复后的版本。

## 4.3.3 — 2026-10-02

- APOD 默认入口更新为 `https://science.nasa.gov/apod/`，按 NASA Science 媒体主体提取标题、说明、日期、署名及原页面链接，支持首页与历史详情页结构。
- APOD 响应式图片优先选取宽度不超过 1600 像素的候选，视频展示媒体链接。清除投稿公告、迁移公告和次日预告，保留旧版页面解析，旧首页配置自动切换到新入口。
- APOD 内置允许新页面和图片主机，延续受限网络请求、透明代理兼容、图片内容校验及缓存边界。相关 129 项回归通过，并完成新首页图片下载与历史详情页的在线验证。
- Pendo AI 解析统一提醒偏移格式，补充星期、重复范围、单次起止时间及局部编辑字段约定，降低日程解析采样温度。明确的原文提前提醒由本地提取校验，创建时的无效空规则回退到开始时提醒，修复重复实例丢失全部提醒的问题。
- Pendo 创建日程时，未指定提醒默认只在日程开始时提醒一次。移除自动添加的提前 1 天、1 小时和 10 分钟提醒。用户明确指定的提前提醒继续保留。
- AI 日程解析提示词使用空提醒数组作为默认示例，并要求仅提取明确指定的提醒。已有日程的提醒配置保持原值。

## 4.3.2 — 2026-09-05

- Pendo 账本页恢复原有筛选布局，以人民币显示金额。
- 清理对应事件监听和可变状态，账本相关的 11 项回归测试通过。

## 4.3.1 — 2026-09-05

- 为 Windows Job 构造器添加显式平台边界，使 Linux 类型检查正确处理 Windows 专用 API。
- 修复 Python 3.11 中取消与操作完成同轮发生时的传播竞态，覆盖插件执行器、OneBot 队列、Minecraft RCON 与 SSH 通道所有权。
- 将 Shell 继承管道的读取纳入原命令预算，父进程先退出时仍按时回收子进程。限制 Coze 请求预算的浮点上溢，并使用显式同步验证线程迟到异常。
- 更正 checker 路由配置路径为 `plugins.xiaoqing_chat.ai.routes.checker`。
- 修复格式检查器报告显式相对路径与仓库外文件时的路径异常，检查模式保持文件内容不变。
- `4.3.0` 标签的 Linux 类型检查未通过，生产发布使用修复后的版本。

## 4.3.0 — 2026-09-05

### 聊天提示词与语义检查收敛

- 缩短回复和 checker 提示词，区分事实、明确假设及用户邀请的推测。完整保留本轮审查证据。
- 删除疑问词驱动的自动删句与缺图固定措辞门禁，确认语义违规后使用重生成流程。
- 默认逐候选执行语义检查，移除请求中强制关闭思考的配置覆盖，使用 8192 token 输出预算、30 秒审查预算及一次重生成上限。总预算透传，单模型超时沿用路由配置，为后备模型保留机会。
- 质量脚本移除生产判定函数依赖，机器指标和独立人工语义结论分别记录。
- 缺图和解析失败时明确说明画面不可用，视觉评价核对文字来源。保留文字创作、翻译和编程任务。checker 路由支持通过 `request_defaults.thinking.type=disabled` 关闭思考。
- 将维护约定并入插件开发指南，清理临时审查文档与文件清单。

### normal 环境真实运行验收

- 使用 `conda activate normal` 启动 `python main.py`，验证全部 30 个插件加载、HTTP/WebSocket 命令矩阵、Pendo API、真实模型回复和压力恢复。
- 压力工具添加动作预览响应头，验收请求直接读取生成的动作。真实 QQ 收发由生产环境负责。
- 修复聊天公开身份的第一人称表达和后台任务关闭预算，进程入口对资源关闭失败返回非零退出状态。
- 生成与审查使用交流约束和实际图像证据，验收独立记录语义结果。用户提及截图且缺少可用图像时，回复明确说明画面未知，历史真实图片保留独立证据边界。
- 按实际业务响应记录上游服务和本机网络限制，生产服务的可用性由实际运行监测。
- 发布前 normal 回归 6,272 项通过、2 项 POSIX 平台跳过，覆盖率 81.09%。815 个代码文件格式、373 个生产文件类型、文档链接及发行包构建检查通过。

### 完整审查修复与代码维护

- 修复标准 HTTP 上报的实际回复通道、投递收据计数与 WebSocket 连接通知生命周期，并明确入站 Bearer 与出站凭据配置。
- 修复全部插件审查确认的持久化、取消回收、资源边界、时间和金额、导入导出、聊天记忆和前端并发编辑问题。
- 将最低 Python 版本统一为 3.11，清理失效兼容分支与无用导入，补充关键边界的中文注释。
- 新增统一代码格式器，Python 转换校验 AST，JavaScript 与 PowerShell 对齐校验非空白 token。CI 使用同一格式检查入口。
- 同步项目手册、插件 README 和架构文档。原始审查确认的 58 项问题已完成修复与对应回归。
- 审查修复阶段验证：6,220 项测试通过、9 项环境相关跳过，综合覆盖率 81.32%。后续发布前验证结果见上文。

### Pendo 日程编辑结果摘要

- 单次日程编辑成功后展示实际落库结果的字段差异。时间差异包含完整日期、中文星期、时刻和日程 IANA 时区。
- 日程时间带动提醒重算时，回复同时展示提醒同步调整结果。标题、地点、分类、标签、内容和备注编辑使用紧凑的修改前后对照。
- 回归覆盖“下周三晚上 8 点”编辑结果、上海时区 UTC 入库和三条提醒同步重算。
- 验证：Pendo 完整测试集 1140 项通过，相关 Ruff 格式、Ruff 检查、369 个生产模块的 Mypy 检查和 `git diff --check` 通过。

### Pendo Web 用户时区统一

- Web 路由在页面装载前读取当前用户持久化的 IANA 时区。总览、日程、待办、笔记、日记、搜索、统计与迁移记录统一按该时区显示时间、判断当天并推导自然日期范围。
- 带偏移时间按真实时刻转换，旧无偏移时间继续解释为用户墙钟，纯日期字段保持 `YYYY-MM-DD` 语义。UTC 持久化格式保持不变，现有时间字段无需迁移。
- 总览日程使用服务端返回的真实时间轴毫秒值判断进行中与已结束状态，日记近期时间和自动标题按用户时区生成。设置保存后立即刷新前端时区运行态。
- 移除通用格式模块中的浏览器本地时区展示接口，迁移导出清单与操作记录也使用当前用户时区。
- 验证：Pendo 完整测试集 1139 项通过，相关 Ruff 格式、Ruff 检查、Mypy 检查与 `git diff --check` 通过。

### Pendo iOS 日历对账

- Scriptable 日历同步按完整 Pendo UUID 原地更新已有事件的标题、起止时间、全天状态和地点，QQ 或 Web 修改日程后不再保留旧时间。
- 同步窗口始终至少回看 30 天。仅在服务端完整窗口内清理带 Pendo 标记和 ID 的已删除、已移出或重复事件，用户自建事件与无 ID 旧事件保持不动。
- 同步通知区分新增、更新、删除、未变化与跳过数量。任何日历写入失败时不推进成功游标，后续运行继续对账。
- Widget 客户端将日程解析、目标日历解析、现有事件索引、单条对账、失效清理和结果格式化拆分为独立边界，删除重复的备注解析与异步包装逻辑。
- 验证：Pendo 完整测试集 1139 项通过，相关 Ruff 检查与 `git diff --check` 通过。

### Pendo UUID 标识统一

- 日程、待办、笔记、日记、账目、日程集合及其 leaf 的新建路径统一生成无连字符的 32 位 UUID。重复 occurrence 和多节点 leaf 改用独立 UUID，日期与节点序号保留在关系字段中。
- 聊天端对新 UUID 统一展示 8 位短标识，Web API 同时返回完整 `id` 与 `display_id`。提醒确认、编辑、删除、引用和集合操作按当前用户解析短 ID。
- 短 ID 多候选时拒绝操作并要求完整 ID。生产存量条目、集合及提醒、审计、引用、FTS 关系已一次性改写为完整 UUID，不建立旧 ID alias，迁移前消息中的旧 ID 自然失效。

### 可配置机器人名称

- `bot_name` 统一注入聊天人格、深度对话、规划器、回复检查、表达学习、历史角色标签和默认上线通知。
- `xiaoqing_chat` 的人物配置保存角色特征与行为边界，普通人格和深度人格统一使用 Core 提供的名称。
- 历史助手消息按角色类型参与重复检查和学习上下文，运行时统一使用当前配置名称展示。

### Core 定时任务投递

- Core 为每个 schedule 独立解析 `group_ids`：字段为列表时使用该列表，字段省略或为 `null` 时使用全局 `default_group_ids`，显式空列表表示该任务没有群投递目标。
- Schedule Manifest 提供 `broadcast`、`targeted` 和 `silent` 三种投递模式，由 Core 统一解释、校验和执行。现有 26 个任务均显式声明模式。
- `scheduled_system` 插件上下文通过 `context.default_groups()` 暴露同一解析结果。Core 拒绝静默任务主动发送，并将目标化群消息限制在该 schedule 的目标群内。
- 新增 `ScheduledDelivery` 目标结果，QingPet 的状态提醒、展示会和周活动结算通过 Core 按群投递。每日重置与到期交易结算保持静默。
- CHIME 清单继承全局默认群，使其逐目标可靠投递与同一 Core 解析结果保持一致。
- 调度、上下文、目标化结果和 Earthquake 可靠投递回归覆盖 Manifest 目标、全局回退、显式空列表和静默发送拒绝。

### Secrets 待确认热更新

- 完整有效的 `secrets.json` 单文件外部变更进入待确认候选，当前已确认凭据、管理员视图和 OneBot 控制通道持续工作。候选在 `/reload` 前保持与插件和认证视图隔离。
- Core 使用当前可信代私聊全部管理员，按字段路径报告新增、删除和修改，通知内容仅包含字段路径。相同候选只通知一次。
- `/reload` 重新读取稳定磁盘来源并原子确认候选。缺失、损坏、不可读来源以及公开配置同时变化继续执行 fail-closed 策略。
- 配置事务、watcher、接口和 OneBot 应用边界回归覆盖候选隔离、通知脱敏、重复抑制、管理员权限与连接不轮换。

### Flickr 公共摄影浏览

- 新增 Flickr 公共只读插件，提供今日精选、关键词与标签搜索、Flickr Commons、用户公开照片、公开相册、连续浏览和照片详情。
- 搜索默认覆盖全部公开许可类型，并提供 CC 与公共领域筛选。每条回复展示作者、许可、拍摄日期、标签和 Flickr 原图页。
- API 请求固定使用 Flickr 官方 HTTPS REST 端点，图片限定为 Flickr 静态域名，并落实 JSON、MIME、字节、像素、尺寸、帧数、会话和缓存预算。
- 浏览会话按私聊用户或“群号 + 用户”隔离并保留 15 分钟。图片缓存位于 `data/flickr/images/`，API Key 由 `secrets.plugins.flickr.api_key` 管理。
- 已有 Flickr secret 路径可通过管理员私聊事务更新。新增路径可通过 secrets 单文件待确认候选和 `/reload` 在线应用。

### 部署配置

- Twitter 抓取目标改为必填配置。缺少目标时返回明确的配置提示。
- GitHub 仓库启用 Secret Scanning 与 Push Protection。

### 在线文档与文档契约

- 根 README 的状态栏和文档导航加入在线项目手册入口 `https://paris.escape.ac.cn/note/XiaoQing/`，GitHub About Website 使用同一地址。
- 逐份复核根目录、文档目录和 30 个插件共 32 份 README，以及 `docs/` 下的专题手册和 Pendo 架构文档，统一使用直接描述现行功能、配置、边界和扩展流程的独立文档结构。
- README 只保留当前能力、使用方法和运行契约。自动化门禁拒绝更新日志、版本或日期标题及“本次更新”式叙述，版本变化统一进入 Changelog。
- Pendo 面向用户的数据功能统一表述为导入导出与 Bundle 传输。数据库 schema migration 保留为现行存储机制，已移除的一次性迁移脚本不再出现在架构说明中。
- 文档契约、Manifest 一致性、相对链接、标题层级、代码围栏和历史叙事扫描通过验证。

### 发布验证

- Windows 本地发布前全量测试通过：`6103 passed, 2 skipped`。
- Ruff formatter、Ruff lint、Mypy 367 个生产模块、compileall 和 `git diff --check` 全部通过。

### 代码与文档质量

- 精简配置候选状态、Flickr 客户端创建与站点校验、词典翻页命令构造中的重复实现，保持各插件公开命令与响应契约稳定。
- 复核根 README、项目手册和插件文档的现行机制表述，并统一近期代码注释的职责边界与叙述方式。

### Pendo Web 日程提醒开关

- Events 详情为每个未到期提醒提供“提前确认”按钮。确认后该提醒不会进入发送队列，按钮原位切换为“重新开启”。
- 单条提醒切换在数据库即时事务内校验所有者、日程类型、提醒归属和 UTC 触发时刻。到期按钮自动禁用，服务端同时拒绝过期请求。

### APOD 透明代理 DNS 兼容

- APOD 的 NASA 固定 HTTPS 页面与媒体支持 Clash 透明代理使用的保留 fake-IP DNS 结果，请求固定解析地址并验证 TLS 主机名、主机白名单、重定向、MIME 和响应预算。
- 兼容入口限定为 `apod.nasa.gov`。整个重定向链要求 HTTPS，其他非公网 DNS 结果由全局安全 HTTP 层拒绝，安全策略拒绝会返回 DNS、代理和 `allowed_hosts` 排障提示。

### Pendo 私聊提醒与 iOS 日历增量同步

- Pendo 日程与待办提醒固定投递到条目所有者 QQ 私聊。群上下文和默认群配置不参与提醒目标选择，回归测试覆盖携带群事件上下文的调度调用。
- Pendo 提醒键统一使用规范 `fire_at_utc`，`reminder_logs.remind_time` 和 `items.remind_times` 保持秒级 UTC，运行时提醒仓储执行严格 UTC 校验。
- 清理事件图、完整重构、提醒键归一和存量时区归一的一次性迁移实现及专用测试。数据库启动不再扫描或改写提醒业务数据。
- Scriptable 新增完整日历窗口接口，日历同步使用独立于主屏摘要的完整日程集合。首次运行查询过去 30 天至未来 30 天，后续从上次成功运行日续传到新的未来 30 天。
- 同步每次执行一次服务端窗口查询和一次 iOS 目标日历查询，按 Pendo 条目 ID 仅新增缺失事件。最长查询窗口为 3660 天，接口、目标日历或写入失败时保留游标供下次重试。
- Scriptable 脚本顶部恢复 `BASE_URL` 与 `TOKEN` 两项直接配置，401 提示引导用户生成并替换 Widget Token。

### arXiv 定时投递可靠性

- arXiv 日报在传输回执到达后通过独立工作线程提交业务日期状态并清理发送 claim，插件热重载后的调度任务保持单日一次投递。
- 明确成功回执提交当日状态，明确失败回执释放 claim 供后续检查重试，结果未知时采用 at-most-once 语义保护已经提交的消息。
- 回归测试覆盖插件执行作用域结束后收到 OneBot 成功回执的生产时序，并验证状态落盘、claim 清理和后续检查去重。

### Pendo AI 日程时间解析

- Pendo 将 AI 返回的日程起止时间和多节点时间统一解释为用户本地墙钟时间，再由持久化层依据用户或日程 IANA 时区转换为 UTC。模型附带的 `Z`、`UTC` 和数值偏移按本地墙钟格式归一。
- AI 解析来源由实际调用路径固定，日程编辑后按规范化开始时间重算原有提醒。回归测试覆盖生产问题中的 `18:00+00:00`、多节点偏移、UTC 存储、北京时间展示和提醒偏移。

### Color 与 Dict 查询体验

- Color 支持名称、拼音、HEX、RGB、CMYK 与主序星光谱型直接查询，新增分页颜色目录、名称/拼音搜索、随机颜色、光谱型目录和语义化管理子命令。原有短选项继续可用。
- RGB、HEX 与 CMYK 查询在缺少精确记录时使用 D65 CIE L\*a\*b\* 和 CIE76 色差返回最接近的传统色。自定义颜色名称支持空格，目录与搜索回复提供可复制的无状态翻页命令。Color 插件版本升至 `0.5.0`。
- Dict 按完整匹配、前缀、词边界和包含关系稳定排序，新增 `--page`、`--size` 与无状态翻页。精确查询缺少完整结果时返回模糊建议和普通查询入口。Dict 插件版本升至 `0.5.0`。
- Core 新增单 token 安全引用工具，Color、Dict、命令矩阵和场景契约共同验证带空格、连字符、分页、权限及错误输入路径。

### Twitter 媒体代理与失败反馈

- Twitter 时间线与媒体下载统一使用插件配置的 HTTP(S) 代理。媒体请求继续限制为三个 Twitter HTTPS 媒体源，并保留跳转、MIME、字节、像素和帧数边界，GraphQL 认证头与 Cookie 不会进入媒体请求。
- `/tw_fetch` 区分“没有新增图片”与“所有媒体下载失败”。全失败时返回代理排障提示，抓取完成后缓存仍为空时返回明确警告。
- 首次全量抓取取消固定 100 张上限，并忽略增量提前停止条件，持续遍历到时间线结束或 `max_pages`。成功后写入按 `user_id` 绑定的小型完成标记。
- 后续抓取继续采用连续两页无新增即停止的增量策略。首次任务中断、状态损坏、媒体下载失败或账号变化时自动重新全量回填。
- Twitter 图片缓存容量提高到 2 GiB，可容纳当前账号完整历史图片与后续增量。文件数量与保存期限继续限制为 5000 项和 90 天。
- `/twimg` 在本地缓存为空时引导管理员执行 `/tw_fetch` 并等待完成通知。Twitter 插件版本升至 `2.0.3`。

### Pendo Web 手机端布局

- 账本明细在窄屏保持紧凑横排，调整分类标签的垂直位置。摘要在独立区域内安全截断。
- 日记月历与面板建立明确的宽度收缩边界。手机端保持完整七列，并以紧凑色条标记有内容的日期。
- 全部详情弹窗的底部操作区在手机端采用两列响应式布局，四个操作按 `2 × 2` 排列并包含底部安全区。
- 弹窗打开期间，“回到顶部”按钮自动隐藏并退出交互层，详情关闭、管理、编辑和删除操作保持完整可点。

### Bot Core 重载完成通知

- `/reload` 保持非阻塞两阶段流程：配置发布并启动后台任务后立即确认，全部插件完成或中止后再向原管理员会话发送一次最终结果与耗时。
- Core 重载任务返回明确的成功状态。异常、quarantine 中止和普通失败统一进入失败通知，通知投递异常只记录日志，不改变插件重载结果。
- 同一后台任务被重复 `/reload` 复用时只登记一条完成通知，后台消息显式绕过原事件收集器。Bot Core 插件版本升至 `0.5.0`。

### QingSSH 图片帮助与批量发送

- 全局插件帮助、`/ssh help`、`/ssh` 快速说明和连接会话帮助统一展示 `showimg <路径或通配符> [--page N]`，并说明该入口在 SSH 连接会话内使用。
- `showimg` 支持 `./`、相对/绝对目录，以及最后一级文件名中的 `*`、`?`、`[]` 通配符。匹配结果按文件名字典序分页，每页 5 张，回复提供前后页命令并覆盖全部匹配图片。
- 图片消息携带全局顺序、匹配总数和远端文件名，每张保持 10 MiB 上限。无参数、无效/越界页码、目录通配符、部分下载失败和发送异常进入明确响应或清理路径。QingSSH 插件版本升至 `2.1.0`。

### 测试套件分层与维护门禁

- 314 个测试模块按 `core`、`transport`、`scripts`、`tooling`、29 个插件和跨插件契约重新分层。插件测试、fixture 与辅助代码归入明确的领域目录，测试路径统一通过稳定根目录常量解析。
- 清理自建 asyncio fallback、失真的兼容测试、Pendo 历史脚本专用断言和 aiohttp 旧适配层。Codex fake、HTTP response/session double、Pendo 数据库生命周期及 monitor/reply checker 公共支撑统一进入 `tests/helpers/`。
- 历史 review/fixes/regressions 测试桶按实际行为域重新命名。10 个超过 1200 行的测试模块完成职责拆分，当前单文件上限由质量门禁固定为 1200 行。
- 测试质量门禁禁止根目录扁平测试、插件根目录散落测试、仓库深度路径推导、历史桶命名和未登记的平台 skip。CI、命令场景、README 验证路径与新目录保持一致。

### Windows 双击安全停服

- 新增 `scripts/stop-bot.vbs` 双击入口，停服完成后显示结果。再次双击 `scripts/run-bot.vbs` 即可启动新进程。
- `scripts/run-bot-monitor.ps1 -Stop` 复用仓库级互斥量与 PID 状态，先结束自动拉起监控器，再按绝对命令路径回收 Bot 日志泵、`main.py`、NapCat 日志泵和指定 NapCat 进程树。
- 停服流程仅匹配当前仓库与指定 NapCat 路径，支持已停止状态下重复执行。隔离 Windows 进程树测试确认无关 Python 进程持续运行。
- CIM/WMI 命令行身份读取增加三次有界重试。持续不可读且当前桌面令牌未提升时请求一次 UAC，提升后的停止实例重新校验全部路径与进程身份。
- 内部提升标记阻止递归 UAC。取消授权、提升子进程失败或提升后身份仍不可读时保持失败关闭，进程停止始终要求经过命令路径身份验证。
- `scripts/sync_to_remote.sh` 将停服入口纳入生产关键文件完整性与 SHA-256 复核。

### 读者文档统一与移动端版式

- 47 份发布范围 Markdown 统一采用面向新用户、部署者或维护者的当前状态说明。根 README 提供单一路径，`docs/` 按概览、上手、架构、开发、API、配置、高级主题、消息流和插件目录分工。
- 29 个插件 README 统一说明使用条件、命令、配置、数据边界、排障和验证。Pendo 与 XiaoQing Chat 的架构文档聚焦内部服务边界和数据流。
- 插件开发指南覆盖 Manifest 全字段、命令继承与冲突、入口顺序、Context、受控 HTTP、外部内容、AI、持久化、服务、capability、错误与敏感审计，并通过 Python 示例语法和运行时 schema 契约测试。
- 配置详解覆盖发行示例的全部 Core 字段、插件命名空间、secrets、字段范围、接纳容量、AI fallback、热重载与重启矩阵。`secrets.json.example` 补充可选 `onebot_token`，文档链接锚点与当前插件 README 对齐。
- `xiaoqing_chat` 上线验收指南覆盖自动化、OneBot、命令、消息段、群聊参与、模型、多模态、记忆、安全、并发和关闭流程，并提供统一报告模板。
- 一级、二级标题采用一致的主题图标和章节分隔线，长文档保持原有信息与链接结构。装饰归一化后的内容指纹 47/47 一致，482 个标题和 435 个章节分隔通过结构审计。
- `.gitignore` 排除本地维护资料。

### 全仓代码清理与内部服务边界收敛

- 按 Core、29 个插件、脚本和测试支撑的顺序完成全仓清理。调用链核验覆盖死接口、空生命周期入口、测试专用生产 API、动态入口和公共契约。
- `core/app/__init__.py` 从约 2025 行收敛为 343 行。`app_config_apply.py`、`app_plugin_context.py`、`app_lifecycle.py` 分别承接配置发布、插件能力签发和生命周期。`XiaoQingApp` 保持同一进程稳定门面与既有启动方式。
- Pendo 保持一个 `Database`、一个 `pendo.db` 和统一事务语义。`db_schema.py`、`db_auth.py`、`db_reminders.py` 分别承接 schema、Web 认证和提醒仓储。`event_editing.py`、`event_views.py` 分别承接日程编辑解析和详情展示。清理已替代的元数据解析器、通用 JWT、测试包装和 Help 顺序常量。
- XiaoQing Chat 清理 Heartflow 同步层和 `http_session` 透传，统一 JSON 根扫描、动态动作返回与投递提交契约。本地存储按字段收窄畸形值，AI、媒体、后台任务和生命周期采用明确降级边界。
- 清除全部 45 个 Mypy 文件级排除项，`python -m mypy core plugins` 实际检查 369 个生产模块。统一 48 个格式漂移文件，707 个 Python 文件通过 Ruff formatter 和 lint。
- 新增发行资源静态门禁，要求 Git 跟踪的插件资源与 setuptools package-data 展开结果完全一致。wheel/sdist 包含 67 个插件资源。训练、实验目录和 Minecraft 本地配置归入外部资产。arXiv 大模型由 `sync_to_remote.sh` 检查并复核 SHA-256。
- 清理阶段验证：串行全量测试 5959 passed、10 skipped。`pytest -n 2` 为 5973 passed、2 skipped。共收集 5975 项。Ruff、Mypy、compileall、38 个 JSON 严格解析/重复键、26 个 JavaScript、Bash/PowerShell/VBS、`pip check`、实包检查和 `git diff --check` 全部通过。缓存清理完成。

### 完整 UAT 运行隔离与发布验证

- `scripts/run_full_uat.py` 在隔离运行期间启用 Inbound Server，并关闭外连 WebSocket 与插件文件监视。验收结束后按原始字节恢复 `config.json`，生产配置可直接用于本地完整 UAT。
- `python main.py` 实际启动验证加载 29 个插件，Pendo Web 正常监听并完成优雅关闭。WebSocket 与 HTTP 命令矩阵、Core 压测、compileall、Ruff、Mypy、pytest 和双 diff 门禁均通过。
- 完整 UAT 最终结果为 5978 passed、2 skipped，覆盖率 80.69%。配置与 secrets 哈希保持一致，端口 12000/12001 正常释放，隔离数据、锁文件和子进程全部完成清理。发布前按 GitHub Actions 参数复测同为 5978 passed、2 skipped，覆盖率 80.68%。
- CI 文档格式门禁覆盖 Markdown 中的 Python 示例。Windows smoke 将 POSIX 进程组专属用例登记为精确的平台预期项，skip 策略继续联合校验节点、原因和运行平台。向量检索候选索引使用显式 NumPy `int64` 数组类型，兼容干净安装中的新版类型定义。
- 可选 Torch 训练用例按节点登记依赖条件，基础安装保持轻量。发行资源门禁使用 NUL 分隔且关闭 Git 路径转义，中文文件名在 Windows 与 Linux 上采用同一真实路径语义。

### 生产代码与 arXiv 模型一体同步

- `scripts/sync_to_remote.sh` 将 `plugins/arxiv_filter/best_model/` 作为生产发布资源，同步前检查模型配置、权重、tokenizer 和训练配置，同步后复核完整性。
- 远端主机和目标目录集中保存在 Git 忽略的 `scripts/sync_to_remote.local.sh`，部署者可直接编辑本机配置。
- 同步复用 `.gitignore` 处理本地缓存和训练产物，并通过 rsync 排除规则保护生产配置、Minecraft 连接配置、日志、数据库、插件缓存、备份和导出。
- 增加 checksum 比对、延迟替换和断点保留。正式同步前校验常规文件，完成同步后逐文件核对关键代码、启动链和 arXiv 运行权重的 SHA-256。
- 脚本默认执行 dry-run，实际写入要求 `--apply --confirm-delete`。进程停服与启动由部署者控制，脚本帮助提供预览、应用和校验顺序。

### 手机端分层命令帮助

- `/help` 文本目录采用渐进式下钻：总览分页显示插件，插件页显示一级入口，命令路径页显示直接子命令，叶节点页显示用法、别名、权限、场景和样例。所有插件共享同一格式。
- 文本菜单与搜索结果采用约 34 个手机显示宽度，在参数边界换行，并提供继续查看、上下页和返回入口。稳定 code、权限和样例集中在叶节点详情。
- `/help json [查询] [page N]` 保持完整字段、扁平目录和分页契约。`bot_core` 插件版本升至 `0.4.0`。

### Minecraft 消息帮助补全

- `/mc help` 现在明确展示 `/mc say <消息>` 全服广播和 `/mc tell <玩家名> <消息>` 定向私信，并说明日志监控启用后玩家聊天、加入和离开等事件会转发到发起连接的 QQ 私聊。
- Minecraft 消息示例采用 `/mc say 大家好`。`say`、`tell`、`tellraw` 通过 RCON 原样执行。
- manifest 的统一帮助示例同步补入广播与私信用法，Minecraft 插件版本升至 `4.0.1`。

### arXiv 源列表与 Codex 摘要身份修复

- `/arxiv` 回复显示 arXiv 源站列表的实际发布日期，推理缓存按源日期隔离。源日期校验异常时返回论文列表并跳过 Codex 投递。
- Codex arXiv 摘要使用“源列表日期 + 规范化论文链接集合”识别历史结果和在途任务。同日列表内容变化会创建新任务，链接顺序、版本号、PDF 后缀和查询参数归入同一规范化集合。
- 新增缓存代际切换、同日多列表任务、运行中任务和规范化集合重发回归测试。`arxiv_filter` 升至 `0.2.0`，`codex` 升至 `1.1.1`。
- Linux 并行发布门禁通过同目录临时文件和原子替换发布 PID 标记，监控器清理测试读取完整快照。

### Shell Git Bash 终端与 Windows 错误提示

- 新增 `config.plugins.shell.terminal` 公开配置：默认终端为跨平台 `direct`，Windows 部署可通过明确的 `executable` 选择 `git-bash`。Git Bash 使用 `--noprofile --norc -c` 启动，配置校验采用 fail-closed 语义和明确路径。
- 命令文本进入 Git Bash 前执行危险模式和首入口启用校验。`/shell list` 按当前终端查询可用入口，`/shell help` 按配置终端展示示例。Shell 插件版本升至 `2.1.0`。
- Windows 生产环境中的 `/shell ls`、`/shell pwd` 支持 Git Bash。程序路径解析错误会转换为清晰的用户提示。
- `/shell list` 分组显示 Bot PATH 可解析入口和缺失入口。启用列表承担命令授权边界，工具安装由部署环境管理。
- `/shell help` 按运行平台和终端展示示例：Windows direct 使用 `cmd /c dir`、`cmd /c cd`，Git Bash 与 Linux/macOS 使用 `ls`、`pwd`。环境和终端路径继续由部署者准备。

### Windows 生产启动链

- 修复 `scripts/run-bot-monitor.ps1` 在 Windows PowerShell 5.1 中通过 `-File`/`run-bot.vbs` 启动时的脚本目录解析问题。相对默认路径在参数绑定完成后解析，脚本目录校验采用 fail-closed 语义。
- 新增源码契约与真实 Windows PowerShell 回归测试，覆盖省略 `-BotRoot` 的默认启动路径以及配置驱动的 Bot 环境变量作用域。监控器测试文件 31 项全部通过。
- 默认路径回归测试使用隔离配置。Windows smoke 固定使用两个 pytest worker，并为 PowerShell 进程启动提供充足的 CI 时间预算。
- `scripts/run-bot-monitor.ps1` 按部署配置、路径解析、进程识别、启动和监控顺序组织。Conda、虚拟环境和 Python 路径由部署者准备，脚本调用 `PATH` 中的 `python`。
- NapCat QQ 账号由 `config/config.json` 的 `napcat_account` 提供，启动器将其作为 NapCat 的第一个位置参数传入。
- 可选的 `mkl_threading_layer` 配置在 Bot 日志泵进程树创建期间设置 `MKL_THREADING_LAYER`，进程创建后立即恢复父进程环境，用于协调 MKL/OpenMP 运行库。
- PID 文件在内容损坏、目标进程结束或 PID 命令行身份变化时清理。CIM/WMI 查询异常采用 fail-closed 语义。监控脚本采用 Windows PowerShell 5.1 所需的 UTF-8 BOM，并由双宿主解析回归覆盖。

### Pendo Web 登录凭据

- `/pendo web token` 的私聊凭据消息包含原始登录 Code。Code 可兑换一次，有效期为 7 天。
- 浏览器 Cookie 会话有效期为 7 天。一次性 Code 和浏览器会话持久化在现有 `pendo.db` 中，凭据正文以摘要登记，Bot 与 Pendo Web 重启后继续按绝对到期时间校验。
- `/pendo web widget-token` 的默认有效期为 365 天，支持按用户持久化登记和 `/pendo web widget-revoke` 主动吊销。
- 登录 Code、浏览器会话和 Widget JWT 的期限参数统一使用秒，并共享同一绝对到期时间计算。浏览器 Cookie/CSRF 与只读 Widget Bearer 的权限边界继续分离。
- 同步更新 Pendo 登录页、命令帮助、配置说明和 Scriptable 文档，并新增登录 Code 原始投递、期限参数和 NapCat 配置启动参数回归测试。
- 验证：`pytest -q -n 2` 全量通过（5941 passed、5 skipped，覆盖率 80.76%），Ruff 全仓检查、307 个生产源文件的 mypy 检查、compileall 与 `git diff --check` 均通过。

## 4.2.0 — 2026-08-05

### v4.2.0 发布

- 发布 `v4.2.0`，收录全量代码审查整改、运行时服务边界、安全默认、统一 AI/VLM 路由、全插件命令 UAT、Pendo 与 XiaoQing Chat 改进，以及发布与运维工具整理后的当前主线。
- 在隔离数据根中完成发布验收：Pendo、QingPet 的 WAL 数据库在布局迁移前通过 `quick_check` 与完整 `integrity_check`，29 个插件完成数据布局升级，并连续三次正常启动、优雅停机和释放端口。
- 完整 UAT 的 WebSocket/HTTP 命令矩阵、动态 CRUD/清理场景、Core 压测、compileall、Ruff、mypy、pytest 与双 diff 门禁全部通过。全量测试为 5914 passed、1 skipped，覆盖率 80.79%，配置逐字节恢复且 secrets 哈希一致。外部依赖与真实付费模型质量测试采用显式 opt-in 阶段。
- 补齐干净环境暴露的可选功能依赖契约：源码 checkout 的完整依赖加入 arXiv 数据与训练层所需的 pandas、scikit-learn，`astro` extra 与 Astro Tools 清单加入宇宙学积分所需的 SciPy。同时固定 Shell 的 Windows 路径规范化语义，并让 Windows 监控器测试探针使用跨平台临时目录 API。

### 全插件命令 WS 联调、Pendo 示例修复与文档同步

- 新增统一 `bash scripts/run_full_uat.sh` 上线验收入口：隔离插件数据、真实启动/优雅停机、HTTP/WS 命令矩阵、动态业务场景、Core 压测及 CI 门禁统一产出可续查报告。外部依赖和付费聊天质量显式选择，插件/命令/用例类型可定点复测。
- UAT 与 Windows 监控器调用当前 `PATH` 中的 `python`。Conda、venv、解释器路径和依赖由部署环境管理。
- UAT 文本子进程显式使用 UTF-8 和 `errors="replace"`，Git Bash 直接运行 `pytest -n 2` 可通过跨平台编码门禁。
- 通过 Inbound WebSocket（`/ws`）联调 Core 与全部 28 个命令插件：370 个命令节点、404 条 `invalid_examples` 和全部 `examples` 均完成实测。外部服务连接异常与凭据过期场景进入插件降级路径。
- Pendo 快捷 token 示例统一采用 `plan:2026-08-01` 与 `deadline:2026-08-01T18:00`，与解析器的 `plan:YYYY-MM-DD`、`deadline:YYYY-MM-DDTHH:MM` 契约一致。
- Dispatcher 文档统一采用 A–G 线性流程：处理门控 → URL → 只喊名字 → 会话 → 命令 → 未知命令 → 闲聊回落。URL 解析位于门控与静音阶段之后。观察入口接收普通聊天候选消息。
- README 与 Core 模块表统一采用真实组件名称，并覆盖 `ai`、`plugin_execution`、`delivery`、`safe_http`、`bounded_http`、`atomic_store`、`bounded_file_cache`、`durable_fanout`、`async_keyed_lock`、`auth`、`inbound_policy`、`lifecycle`、`public_errors`、`sensitive_audit` 和 `version`。
- `docs/03-plugin-development.md` 提供五步插件教程，覆盖子命令、`command_invocation`、`data_dir`、加载与测试。README 提供教程入口。
- 验证：Git Bash `pytest -n 2` 收集 5915 项并以退出码 0 完成（5914 passed、1 skipped）。UAT runner 与编码门禁聚焦回归 8 passed，Ruff 与 `git diff --check` 通过。对修正后的 `plan:`/`deadline:` 快捷 token 和真实 WS 命令路径均已实测。

### 统一 AI/VLM 模型注册表与路由

- 新增 `core/sdk/ai.py`，为 OpenAI API 兼容服务提供统一受控路径：公开连接信息位于 `config.ai.providers`，模型 profile 与模态位于 `config.ai.models`，插件在 `config.plugins.<plugin>.ai.routes` 声明有序模型链与调用预算，API Key 位于 `secrets.ai.providers`。
- `XiaoQingApp` 为每个插件构造绑定插件名的窄 `AIService`。调用方提供 route、messages 和任务级参数。provider 密钥与配置命名空间由 Core 管理。每次 `complete()`/`list_models()` 读取最新配置快照。
- route 首个 profile 为主模型，并对可恢复错误按序 fallback。认证与参数错误直接返回，整条链受 `total_timeout_seconds` 约束。管理员可通过 `pinned_model` 指定 profile。响应用 `AICompletionResult` 返回内容、路由和尝试信息。
- 同步 `docs/04/06` 的统一 AI/VLM 注册表说明。

### 运行时版本解析

- 新增 版本解析模块，从 `pyproject.toml` 或已安装 wheel 元数据解析运行时 `VERSION`（当前 `4.2.0`）。`/health`、Inbound Server 等统一读取该值。

### 崩溃安全的定时通知扇出、投递回执与有界文件缓存

- 新增 定时消息投递模块：为定时通知按目标记录崩溃安全进度，进程重启后从持久检查点继续投递。
- 新增 `core/sdk/delivery.py`：提供进程内投递回执，支持“先确认送达再提交插件状态”（commit-after-ack），HTTP 响应/WS Action 写入失败会回滚已附加的回执。
- 新增 磁盘缓存模块：提供 TTL、LRU、条目与字节上限的崩溃安全磁盘缓存，供插件统一复用。

### 打包、CI 与仓库行尾统一

- 引入 `.gitattributes` 行尾策略：仓库文本统一以 LF 存储与检出（`* text=auto`，`.py/.toml/.json/.yml/.md` 等 `eol=lf`），Windows `cmd/vbs` 使用 CRLF。本次大体量 diff 来自行尾归一化。
- 精简 `Dockerfile` 与 `.dockerignore`，新增 `MANIFEST.in` 规范打包内容，新增 `.github/dependabot.yml`。精简 `tests.yml` 工作流。
- 删除 `dependency-locks` 工作流与 `requirements/` 锁文件目录。仓库通过根目录 `requirements.txt` 维护直接依赖，由 pip 按当前 Python 和平台解析。

### 补充清理（代码审查闭环之外）

- 清理代码审查过程文件、覆盖率制品、运行时路径清单和已替代的发布脚本。
- 清理插件过程文档与已替代的 AI 客户端。Pendo AI 调用统一进入 `core/sdk/ai.py`，XiaoQing Chat PFC 阶段由类型化协调器承接。

### 全量代码审查整改闭环

- 完成 285 项代码审查整改：统一高权限边界、网络与输出预算、事务/幂等、隐私隔离、取消清理、发布制品和测试可信度门禁。
- 删除 Sony 签到死实现、ADNMB 死模块、QingPet 已替代 API、手工 pytest runner 与已跟踪的 `coverage.json`。生成型 coverage 文件统一由 `.gitignore` 管理。
- 将 Xiaoqing Chat 回复生成、PFC 和 Codex runner 拆成有类型的阶段协调器，并用 AST 回归门禁限制重新膨胀。
- QingPet 群统计采用常数次聚合查询，`users.coins` 作为余额权威来源，并加入基于持久检查点与 `asset_ledger` 净变动的差异检测。
- 同步插件开发/API/高级用法、Voice/Signin 示例、Pendo 依赖说明和真实 GitHub 项目链接。

### 远端同步脚本交付

- 将 `scripts/sync_to_remote.sh`、固定根目录哨兵、运维说明和安全契约测试纳入版本化项目资产，干净 checkout 可直接预演同步。
- Shell 脚本采用 LF，`scripts/sync_to_remote.sh` 在 Git 索引中保留可执行位，默认模式为 dry-run。

### Pendo Web 细节优化与 Token 有效期延长

- Pendo 插件配置中的 `WEB_TOKEN_EXPIRE_HOURS` 设为 168 小时（1 周）。
- 统一 Pendo Web 中（如 `notes.js`、`tasks.js`、`transfer.js` 等）的所有日期输入框为 `YYYY-MM-DD` 的文本输入形式，去除自带的日历弹出，向账本快速记账对齐，方便直接键盘录入。
- `ledger.js` 的“自定义时段”日期框采用独立整行布局，完整展示两个日期输入框。
- 统一日期输入框样式：去除了默认的数字加粗，取消了输入框获取焦点时的底色填充，保持各页面一致的视觉体验。

### Pendo 待办轻量创建

- 简化 `/pendo todo add` 空参数交互流程：默认询问待办内容和计划日期，计划日期确认后立即创建待办。截止时间、提醒、分类、优先级和标签通过单行快捷参数提供，新增回执聚焦用户填写的字段。
- `/pendo todo add <内容> ...` 支持 `plan:`、`deadline:`、`remind:`、`cat:`、`p:` 和 `#标签` 等单行高级参数。后续 session 步骤承担交互式扩展字段。
- 同步 Pendo README、聊天帮助和插件文档，让默认交互与高级参数的分层更清楚。
- 已执行 `python -m pytest tests/plugins/pendo -q`、`python -m pytest tests/plugins/pendo tests/plugins/pendo -q`、`python -m compileall plugins/pendo/main.py plugins/pendo/handlers/task.py -q` 和 `git diff --check`。

### arXiv 筛选自动摘要

- `/arxiv` 和工作日定时筛选先发送论文列表，再把所有 positive 论文链接后台投递给 Codex `astro-ph` 会话生成 Markdown 摘要。论文列表提交与摘要任务采用独立消息链路和错误边界。
- Codex `astro-ph` 会话按需自动创建，初次使用会先投递静默初始化任务，再投递当天链接。同日成功结果可直接重发，其他状态会创建摘要任务。
- 摘要 prompt 引导 Codex 读取工作目录下的 `arxiv-summary-methodology.md`，方法正文由工作区文件统一维护。
- `astro-ph` 默认受保护，删除需要 `/codex delete astro-ph --force --protected`，历史目录会归档到 `plugins/codex/data/deleted_sessions/`。
- 将 arXiv 摘要业务收拢到 `plugins/codex/arxiv_summary.py` 和 `plugins/arxiv_filter/main.py`，Codex 主队列仅保留通用 metadata、队列、归档和发送能力。
- 同步根 README、`docs/00-09` 中涉及 `arxiv_filter` 和 `codex` 的配置、消息流、运行时数据和插件手册说明。
- 已执行 `python -m pytest tests/plugins/arxiv_filter/test_arxiv_filter.py tests/plugins/codex -q`、`git diff --check` 和新增/改动文件尾随空白检查。

## 2026-05-24

### Pendo 群聊隐私会话续写

- Pendo 隐私模式将群聊多轮命令的提示与 session 一并建立在私聊作用域，并记录来源 `group_id`。
- Pendo 回复作用域辅助逻辑根据隐私配置选择私聊或群聊 session，后续消息沿同一作用域继续处理。
- 将该逻辑接入待办交互添加、账本交互记账、日记模板和日程补充信息/冲突确认会话，并更新 Pendo README 的群聊隐私模式说明。
- 补充 Pendo session 回归测试，覆盖群聊隐私模式下的私聊续写，以及隐私模式关闭时继续使用群聊 session。
- 已执行 `python -m pytest tests/plugins/pendo -q`、`python -m compileall plugins/pendo/main.py plugins/pendo/commands/session.py plugins/pendo/handlers/task.py plugins/pendo/handlers/ledger.py plugins/pendo/handlers/diary.py plugins/pendo/handlers/event.py` 和 `git diff --check`。

## 2026-05-18

### Pendo 待办交互添加

- `/pendo todo add` 的空参数形式进入多轮交互，依次收集待办内容、计划日期、截止时间、提醒时间、分类、优先级和标签。
- 保留 `/pendo todo add <内容> ...` 的单行快捷添加方式，并继续支持 `plan:`、`deadline:`、`remind:`、`cat:`、`p:` 和 `#标签` 等参数。
- 交互式添加的扩展字段可输入 `0` 采用默认设置，包括默认计划日期、开放截止时间、提醒关闭、默认分类、优先级 3 和空标签。
- 补充 Pendo todo 回归测试，覆盖空参数 session、带参数快捷添加、默认值流程和计划日期校验提示。
- 已执行 `python -m pytest tests/plugins/pendo -q`、`python -m pytest @files -q`（`files` 为 `tests/plugins/test_pendo*.py`）、`python -m compileall plugins/pendo -q` 和 `git diff --check`。

## 2026-05-15

### Pendo Web 账本筛选样式

- 统一 Ledger 页面“筛选范围”中金额上下限输入框与时段、分类筛选框的高度、内边距、边框、圆角、背景和字重。
- 金额筛选输入框的 hover/focus 状态与同区域 custom select 采用一致视觉规则。快捷记账金额框和自定义日期框保留各自样式。
- 已执行 `node --check plugins/pendo/web/static/js/pages/ledger.js`、`git diff --check`，并通过 Pendo Web demo 页面检查关键 computed style。

## 2026-05-12

### Codex 图片结果透传

- 调整 `plugins/codex` 的运行时数据布局，将每个 Codex 标签的对话记录、图片副本和任务 artifacts 收拢到 `plugins/codex/data/session/<label>/`。
- 每次 Codex 任务自动追加图片输出约定：生成图片保存在本任务 artifacts 目录，并在最终回复中标出路径。
- 任务完成后解析最终文本和 artifacts 目录，并兜底扫描 `$CODEX_HOME/generated_images/` 中本次任务期间新增的图片，把本地图片复制到会话图片目录，并通过 QQ image 消息段随文字结果回发。长文本会先分段再发送图片。

## 2026-05-10

### Codex 后台任务插件

- 新增 `plugins/codex`，通过 `/codex create <name> [cwd:<path>]` 创建 Codex 会话标签，通过 `/codex <name> <任务>` 向指定会话投递任务。
- Codex 任务使用插件内部独立队列，框架 Session 专注聊天交互。同一标签内串行执行，各标签按 `max_parallel_jobs` 并行执行，完成后主动回发 `[codex:<label> #<job_id>]` 结果。
- 支持 `/codex list`、`/codex status`、`/codex cancel`/`stop`、`/codex clear` 和 `/codex delete`，并支持创建会话时指定工作目录。
- 新增 Codex 路径归一化和允许目录校验。默认工作目录为 `C:/Users/user/Desktop/XiaoQing/XiaoQing_Codex`，用户可在 QQ 中统一使用 `/` 斜杠输入路径。
- 将 Codex 会话索引和每个标签的对话 JSONL 保存到 `plugins/codex/data/`，运行时数据继续由 `.gitignore` 排除。

### Shell 路径解析改进

- 改进 `plugins/shell` 的参数拆分和路径识别，Windows 反斜杠在参数中完整保留。
- 用户可在 QQ 中统一输入 `/` 斜杠路径，插件按 Bot 所在系统归一化。URL、`cmd /c`、`xcopy /Y` 等参数由独立规则分类。
- Windows 的 `copy`、`del`、`type` 等 Shell 内建命令通过 `cmd /c` 执行。`cp`、`xcopy`、`robocopy` 等外部程序可直接执行。

### Pendo 账本录入

- `/pendo ledger add` 的空参数形式进入交互式记账，金额和描述使用文本输入，交易类型和分类使用数字选择。
- 保留 `/pendo ledger add <金额> <描述> ...` 的单行快捷记账方式，支持 `cat:`、`in/out` 和 `date:` 等参数。
- 补充 Pendo ledger 和主入口测试，覆盖交互步骤、默认值、方向校验和快捷录入。

### 文档同步

- 更新根 README、`docs/00-09`、`docs/README.md`、Pendo README、Shell README 和 Codex README，让项目手册描述当前项目结构、命令、配置、后台队列和路径规则。
- 补充 `PluginContext.send_action()`、后台任务队列、Codex 配置、Shell 配置、Pendo ledger 交互记账和插件统计说明。
- 检查 README 和 `docs/*.md` 的文档口吻，保持为项目说明和使用手册。更新流水账只保留在本 CHANGELOG 中。

### 验证

- 已执行 `git diff --check`。
- 已在维护者本地 Python 环境执行 `python -m pytest tests/plugins/codex tests/plugins/shell/test_shell_plugin.py tests/plugins/pendo -q`，结果为 `180 passed`。

## 2026-05-08

### Pendo Web 端口整理

- 将 Pendo Web 默认端口从 `8765` 调整为 `12001`，避开 Windows TCP excluded port range 导致的 `WinError 10013` 绑定失败。
- 统一本地端口说明：OneBot/NapCat 保持 `11000`/`11001`，XiaoQing inbound 使用 `12000`，Pendo Web 使用相邻的 `12001`，备用示例使用 `12002`/`12003`。
- 更新 README、Pendo 文档、配置文档、Scriptable 小组件说明、nginx 反向代理示例和 Pendo 测试说明中的默认地址。
- 已在生产 Windows 主机上验证 `127.0.0.1:12001` 和 `127.0.0.1:12003` 可绑定。已执行 `pytest tests/core/test_config_loading.py tests/transport/test_server_http_ws.py tests/plugins/pendo tests/plugins/pendo` 验证相关配置、inbound server 和 Pendo 回归覆盖。

## 2026-05-07

### xiaoqing_chat 拟人对话自然度改进

- 新增 `humanize` 配置，支持按输入阅读量和输出长度计算拟人化打字等待，并在多段回复之间加入可配置的间隔。
- 调整人格状态刷新策略，让当前 mood 在有效期内保持稳定，长时间空闲后重新抽取，减少每轮都换状态导致的语气漂移。
- 收紧 prompt 和 reply checker 的语气约束，降低“哈哈”“笑死”“啊这”等填充开头的连续复用概率。陌生话题优先表达置信度或提出澄清问题，内容生成以完整语义为准。
- 表情包注入逻辑让达到配置阈值的高频学习表达进入上下文，低频表达进入审核流程。
- 重写媒体分析提示词，让图片/表情包描述先保持客观。新增可选的梗背景提取、缓存和上下文标记，用于降低只读到图中文字就强行接梗的情况。
- 补充 reply checker、表达注入、拟人打字延迟和 mood 生命周期测试。已执行 `python -m compileall -q plugins/xiaoqing_chat`、`git diff --check`、`python -m pytest tests/plugins -k "xiaoqing or reply_checker" -q` 验证。

## 2026-05-03

### Pendo Web 待办与账本界面修复

- 修复 Pendo Web 待办概览中“今天与滞后”任务最多只返回 6 条的问题，让今天和已滞后的待办完整展示。
- 调整待办列表页的展示方式，减少多层圆角容器嵌套，改用更扁平的分区和行式任务列表。
- 优化 Pendo Web 账本页的快速记账和筛选范围表单布局，统一字段网格、标签和金额筛选输入框宽度。
- 已执行 `pytest tests/plugins/pendo tests/plugins/pendo tests/plugins/pendo -q` 验证相关 Web 回归覆盖。

## 4.1.0 — 2026-05-01

### 文档体系整理

- 重写根目录 `README.md`，把 XiaoQingBot 描述为可长期运行的 QQ 机器人项目，并补充核心能力、代码结构、消息处理概览、部署、插件、测试和排障入口。
- 重写 `docs/README.md`，把 `docs/00-09` 的阅读顺序、目标读者、插件文档入口和维护约定整理成清晰目录。
- 系统更新 `docs/00-overview.md` 到 `docs/09-plugins.md`，让这些文档成为当前项目状态的项目手册。文档覆盖项目定位、快速开始、系统架构、插件开发、核心模块、API、配置、高级用法、消息链路和内置插件。
- 调整文档语气，减少流水账、问句、夸张表达和硬邦邦的说明。保留技术准确性，同时让阅读体验更自然。
- 更新 `docs/pendo-scriptable-widget.md`，说明 Pendo iPhone Scriptable 小组件的只读接口、配置方式和日常使用场景。

### Pendo 文档与测试资料整理

- 为 `plugins/pendo` 保留插件级 `README.md` 和 `ARCHITECTURE.md` 两个入口。README 面向日常使用和部署，ARCHITECTURE 面向维护者理解数据模型、命令、Web API、调度和导入导出。
- 删除与 README 高度重复的 Pendo 旧版使用说明，由 `plugins/pendo/README.md` 统一承载使用说明。
- Pendo 的正式验证入口统一为仓库内自动化测试。本地黑盒测试说明和执行记录由 Git 忽略规则管理。
- 清理 Pendo test reports，只保留 final report、关键截图、迁移样例、完整测试脚本和有复盘价值的报告。中间过程文件和一次性结果文件已移出版本控制。

### xiaoqing_chat 文档与测试资料整理

- 为 `plugins/xiaoqing_chat` 新建插件级 `README.md` 和 `ARCHITECTURE.md`。README 说明拟人聊天、多模态收发、attention gate、频控、记忆、planner、reply checker、表情包和测试命令。ARCHITECTURE 说明主链路、上下文构建、should_reply、planner、回复生成、多模态发送、记忆和实验框架。
- 调整 `plugins/xiaoqing_chat/xiaoqing_chat测试.md`，让它成为完备测试 prompt。测试要求先读取或创建 `CURRENT_RUN_ID`，再从 `xiaoqing-test-results.jsonl` 重建进度，并按 case_id 矩阵继续执行。
- 把最新拟人测试框架写入 xiaoqing_chat 测试 prompt。测试覆盖大群聊天、文本、QQ face、NapCat mface、图片、表情包、reply 引用、上下文共指、频控、planner、reply checker 和多轮对话。
- 保留 xiaoqing_chat 中有价值的 test reports，例如 3000 轮对话信息、最终分析报告和关键数据。清理中间状态文件，减少仓库噪声。

### xiaoqing_chat 回复决策改进

- 改进 should_reply 主路径，把 `@`、bot name、reply-to-bot、上下文共指和群聊插话统一放到 attention gate 中处理。
- 共指识别覆盖最近上下文、Bot 相关代词和显式 mention，提升“小青”相关指代场景的召回率。
- 清理 `heartflow.weight_mentioned` 等脱离主回复决策的重复权重逻辑，收敛 planner、frequency control 和 attention gate 的职责。
- 调整频率限制设计，让基础冷却、群聊随机插话、强触发和上下文触发分层执行。强触发直接进入对应回复路径。
- 补充 xiaoqing_chat 单元测试和拟人实验测试，覆盖 attention gate、频控、多模态消息接收、媒体回复和上下文触发。

### 仓库维护

- 整理 `.gitignore`，忽略插件实验输出、测试中间产物、运行日志、缓存文件和本地状态文件。
- 检查 `plugins/xiaoqing_chat/experiments` 的归档价值。实验代码和可复现脚本保留，批量输出和临时数据进入忽略规则。
- 新增根目录 `CHANGELOG.md`，作为项目级更新记录入口，后续维护时按日期记录每次改动的内容、影响范围和验证结果。

### Pendo 账本录入简化

- 简化 Pendo 账本添加流程，减少日常记账时需要输入的参数。
- 调整账本 handler、主入口和相关文档，保证新流程在聊天命令和插件说明中保持一致。
- 扩展 `tests/plugins/pendo`，覆盖账本录入的常见参数组合和回归场景。

### Pendo 文档刷新

- 刷新 Pendo README、架构说明、项目 README、docs 目录和插件清单中的 Pendo 相关说明。
- 梳理 Pendo 数据模型、Web 控制台、Scriptable 小组件、迁移、备份和排障信息。

### Pendo 带时区提醒解析

- 提醒解析支持带时区时间。
- `plugins/pendo/utils/validators.py` 统一处理带时区的既有提醒记录，迁移和提醒加载采用明确的时间规则。
- `tests/plugins/pendo` 覆盖带时区提醒的数据升级路径。

### 插件测试资料纳入版本控制

- 将 Pendo 和 xiaoqing_chat 的测试 prompt 纳入仓库，作为插件级测试入口。

### Pendo redesign 覆盖扩展

- 扩展 Pendo redesign 的命令、Web、迁移和回归测试。
- 增加 dashboard、settings、transfer 等 Web 表面的覆盖。
- 修复 scheduled command、transfer bundle、settings API 和 dashboard overview 中发现的回归问题。

## 2026-04-30

### Pendo redesign 流程加固

- 加固 Pendo 事件、待办、笔记、日记、账本、搜索、设置、导入导出和 Web API 的核心流程。
- 调整 command router、handler、service、model、Web API 和前端页面，让 redesign 后的数据模型在聊天命令和 Web 控制台中保持一致。
- 增加测试报告、黑盒测试脚本、浏览器截图、迁移样例和 pytest 覆盖。
- Windows PowerShell 测试命令先枚举 pytest 文件，再把明确路径交给 pytest。

### Pendo 测试输出忽略

- 更新 `.gitignore`，将 Pendo redesign 的测试中间报告、浏览器运行输出和生成数据排除出普通版本控制。
- 仓库保留 final report、脚本和关键截图。一次性测试文件由 Git 忽略规则管理。

## 2026-04-29

### Pendo 事件引用和子节点校验

- 修复 Pendo note reference 编辑时引用信息丢失的问题。
- Pendo event collection children 增加合法性校验，事件树仅接纳有效子节点。
- 合并 pendo redesign 分支期间同步 master 上的修复。

### xiaoqing_chat 多模态回复改进

- 改进 xiaoqing_chat 的媒体回复链路，让主 LLM、prompt builder、reply checker 和 marker resolver 可以更稳定地处理图片、表情包和 QQ face 标记。
- 将 xiaoqing_chat 媒体资源存放到 data 目录，减少插件代码目录和运行数据混在一起的问题。
- 在收到 emoji 时保留可见文本，让 LLM 和 reply checker 能理解表情上下文。
- 修正文档中的媒体库路径，减少部署时的路径歧义。

## 2026-04-28

### xiaoqing_chat 主链路简化

- 重构 xiaoqing_chat 回复链路，媒体回复与 planner 逻辑归入统一阶段协调器。
- 引入统一的 media marker resolver，让图片、表情包、QQ face 和 mface 的发送标记由一个模块解析。
- 调整 frequency control、context builder、reply generator、reply checker、memory retrieval 和 runtime state，让主链路更清楚。
- 更新 README、docs 配置说明和高级用法，记录新的插件配置和多模态发送方式。
- 增加 xiaoqing_chat runtime hardening、review regression、prompt builder、media 和 reply checker 测试。

## 2026-04-25

### Pendo 笔记流程改进

- 改进 Pendo note workflow，优化笔记创建、引用、更新和展示的体验。
- 单个事件详情中的操作按钮采用明确标签。
- Pendo event fixture 与当前数据模型保持一致。

### 核心与 LLM 兼容修复

- 修复 inbound manager status provider 的绑定问题，保证运行状态查询能拿到正确 provider。
- 透传 vision LLM extra payload，让多模态模型调用可以收到额外参数。
- 修复 xiaoqing planner 和 checker 的边界情况，减少规划和检查阶段的误判。

## 2026-04-24

### Pendo event graph 对齐

- Pendo event graph 统一承载事件叶节点路径。
- 对齐 Pendo markdown export 与 event graph，保证导出结构能反映多节点事件关系。
- 对齐 Pendo Web 表面与 event graph，让 Web API 和前端页面围绕同一套事件模型工作。

### xiaoqing_chat 和 Pendo 小组件加固

- 改进 xiaoqing_chat 的回复流和模型处理，减少多模态上下文和模型调用之间的边界问题。
- 加固 Pendo Scriptable 小组件的数据拉取流程，降低移动端小组件读取失败时的影响。

## 2026-04-23

### Pendo 调度和提醒修复

- 改进 Pendo 调度任务与提醒发送逻辑，让提醒、日程和后台任务之间的行为更稳定。
- 收紧提醒状态更新和调度触发条件，提醒去重与确认语义由明确状态驱动。

### xiaoqing_chat 媒体链路整理

- 精简 xiaoqing_chat 媒体处理流程，把入站媒体、上下文构建和发送标记之间的职责进一步拆清楚。
- 更新忽略规则，本地 worktree 目录由 `.gitignore` 管理。

## 2026-04-22

### Pendo 里程碑提醒语义修复

- 在 Pendo 提醒中补充 milestone briefings，让复杂事件和阶段性安排能给出更有用的提醒摘要。
- 收窄确认语义，降低普通文本被错误识别为确认操作的概率。

## 2026-04-21

### v4.0.0 发布

- 发布 `v4.0.0`，将 xiaoqing_chat 多模态回复链路、Pendo Web 和文档整理后的状态作为新的主线版本。
- 调整面向最终用户的文档语气，让 README 和插件说明更接近日常使用场景。

### xiaoqing_chat 多模态回复加固

- 修复 xiaoqing_chat 多模态回复中的边界情况，提升图片、表情和文本混合消息下的稳定性。
- 媒体片段与 OneBot emoji 使用统一传输规则，发送端 marker 与消息段保持一致。
- 改进回复流和 emoji 修复流程，让 reply checker、媒体解析和最终发送之间的衔接更稳定。
- 更新 xiaoqing_chat 文档，记录新的媒体回复行为和修复流程。

### arxiv_filter 测试兼容

- arxiv_filter 训练测试根据 pandas 可用状态选择执行，普通测试套件保持独立。

## 2026-04-20

### xiaoqing_chat 媒体回复管线重构

- 改进 xiaoqing_chat 媒体回复，让文字回复、图片回复、表情包和 QQ face 能在同一条回复管线中组合。
- 重构媒体回复 pipeline，分散 helper 归入统一处理阶段和状态模型。
- 为后续 marker resolver、reply checker 和多模态上下文统一打基础。

## 2026-04-19

### xiaoqing_chat 图片对话与表情分析

- 增加 xiaoqing_chat 图片对话能力，让插件可以把图片内容纳入群聊理解和回复生成。
- 更新 xiaoqing_chat `0.2.0` 文档，说明图片对话、多模态配置和使用方式。
- emoji 图片、动画表情和媒体上下文进入语义分析流程，并携带结构化媒体描述。

### Pendo 事件编辑和提醒改进

- 改进 Pendo 事件编辑和提醒行为，强化日程修改、提醒生成和提醒展示之间的一致性。
- 调整 watcher 默认值和插件配置行为，减少默认配置下的意外文件监听或热重载问题。

### 审计修复和文档整理

- 修复核心框架和多个插件中的审计发现，覆盖运行时、插件配置、媒体上下文和测试边界。
- 处理 review follow-up 和 remediation 项，恢复 review checklist，并把临时 review notes 从项目文档中移到本地。
- 更新 runtime、xiaoqing_chat 与 Pendo 的对应文档，使接口说明与实现保持一致。

## 2026-04-17

### Pendo 小组件和笔记标题解析

- 细化 Pendo Scriptable 小组件展示和同步行为。
- 改进 Pendo 笔记标题解析，让快速记录和后续检索更稳定。

## 2026-04-15

### Pendo 日历视图和小组件同步

- 优化 Pendo 日历视图，让事件浏览和时间范围展示更清楚。
- 调整 Scriptable 小组件同步逻辑，改善移动端摘要更新。
- 重构小组件背景处理，支持 iOS 原生动态深色模式切换和透明装饰。

## 2026-04-14

### Pendo Web 小组件和服务流程

- 改进 Pendo Web 小组件相关接口和 Web server 流程。
- 调整小组件读取路径和服务端响应，让 Scriptable 侧的数据获取更稳定。

## 2026-04-12

### Pendo Scriptable 小组件

- 增加 Pendo Scriptable widget 支持，把 Pendo 的日程、待办、提醒和摘要信息放到 iPhone 主屏。
- 为小组件准备只读接口和脚本入口，方便移动端查看当天信息。

## 2026-04-08

### Pendo Web 演示和日期范围

- 改进 Pendo Web demo access，让演示模式更容易启动和验证。
- 优化 Web 端日期范围处理，减少看板、统计和演示数据中的时间边界问题。
- 加固 demo import paths，使演示程序在各运行目录下使用稳定导入路径。

## 2026-04-06

### Pendo 笔记解析和多行输入

- 改进 Pendo 笔记解析与帮助文本，让创建笔记、补充内容和查询笔记的命令更清楚。
- 多行笔记输入完整保留换行内容。

## 2026-04-03

### Pendo 提醒和账本交互

- 改进 Pendo 提醒消息结构，让提醒内容更容易阅读，也更方便后续确认或处理。
- 调整 Pendo 账本添加对话顺序，让交互式记账更接近日常输入习惯。

### xiaoqing_chat 群聊参与度

- 提高 xiaoqing_chat 在群聊中的参与度，让普通群聊插话更积极。
- 为后续 attention gate、频控和拟人程度测试提供更高的基础参与率。

## 2026-04-01

### Pendo Web Token 输入修复

- 修复 Pendo Web 粘贴 token 消息的识别问题。
- 允许用户从聊天端或其他来源复制 token 后直接粘贴使用，减少登录流程中的失败点。

## 2026-03-31

### Pendo Web 细节修复

- Pendo Web 图表范围和 token 投递采用统一规则，各页面共享统计口径。
- 优化 Pendo Web 移动端 UI，让小屏幕下的导航、卡片和表单更可用。
- 改进 Web 搜索结果展示，提升笔记、事件、账本和待办混合查询时的可读性。

## 2026-03-30

### Pendo Web 过滤、统计和导出修复

- Pendo Web filters 和 stats ranges 共享筛选条件与统计区间定义。
- 增强 Pendo exporter、日记分析和笔记 UI，提升数据导出、复盘和浏览体验。
- 支持笔记命令显式传入标题和正文，让聊天端创建结构化笔记更可靠。
- FastAPI 导入、任务显示和对应文档完成统一。

### 测试和依赖稳定性

- 修复 dict 与 earthquake 插件的 pytest 稳定性问题。
- Pendo Web auth 和 transfer 测试根据 PyJWT 可用状态选择执行，基础测试套件保持独立。
- 处理 scheduled shutdown cancellation 和 CI 依赖问题，让测试结束和后台任务清理更稳。

## 2026-03-29

### Pendo Web 传输和分析增强

- 扩展 Pendo Web transfer 能力，改进数据导入、导出和迁移流程。
- 增强 Pendo analytics，让 dashboard 和统计页面能提供更有用的概览。
- 修复调度关闭取消和 CI 依赖相关问题，降低测试环境中的偶发失败。

## 2026-03-28

### Pendo 命令保护和日记心情

- 细化 Pendo 命令 guard，参数完整性与格式在业务处理前统一校验。
- 优化日记心情 UI，让日记记录和展示更直观。

## 2026-03-27

### Pendo Web UI V3.0 合并

- 合并 Pendo Web UI console，形成包含 dashboard、events、tasks、ledger、notes、diary、search、stats 和 settings 的 Web 页面套件。
- 增加 PyJWT、FastAPI、uvicorn 等 Web UI 依赖。
- 修复子路径 nginx 部署下的 API 前缀和相对路径问题，让 `/pendo` 子路径部署可用。
- 加固 Pendo event reminders 和 edits，减少 Web UI 与聊天命令同时操作事件时的状态问题。

### 文档 V3.3.0 刷新

- 更新根 README、`docs/00-overview.md` 和 `docs/09-plugins.md`，突出 Pendo Web UI 能力。
- 对全量文档做 V3.3.0 级别刷新，覆盖架构、插件、部署和使用说明。
- 清理过期的计划类文档目录，并把 pytest 临时目录集中到 `.pytest_cache`。
- 对 README 和 docs 做视觉风格刷新，补充徽章、提示块和更清晰的入口说明。

## 2026-03-26

### Pendo Web UI 视觉重构

- 重新设计 Pendo Web UI，统一页面布局、导航、模块颜色和交互视觉。
- 为后续移动端 polish、过滤栏和页面组件一致性修复打基础。

## 2026-03-25

### Pendo Web UI 从零搭建

- 增加 Pendo Web 配置和 Web 包结构，建立 FastAPI server、依赖注入、API router 和静态资源入口。
- 增加 JWT auth 模块和对应测试，提供 Web 控制台登录基础。
- 增加 auth、items CRUD、dashboard、search、stats、settings、config 等 API endpoint。
- 增加聊天命令入口，用于管理和打开 Pendo Web UI。
- 增加 HTML shell、CSS 样式、JS router、API client、store 和 app bootstrap。

### Pendo Web 页面套件

- 增加 dashboard、events calendar、tasks kanban、ledger quick-add、notes card grid、diary timeline、search、stats 和 settings 页面。
- 增加共享 UI 组件和 Chart.js loader，并在 dashboard 和 stats 中复用图表加载逻辑。
- 重做 select 元素和 filter-bar 视觉，让筛选控件更明显、更一致。
- 重构 ledger 页面体验，修复排序和分页问题。

### Pendo Web 修复和文档计划

- 修复 API 错误处理、chart-loader 路径、Web help、API response format、FAB menu 和多处 UI 数据问题。
- 增加 Pendo Web UI 设计 spec、review 修订和 20 项实现计划。
- 改进 Pendo 列表命令的字段过滤，账本日期范围解析委托给通用时间解析逻辑。

## 2026-03-24

### Pendo 账本能力落地

- 增加 `LedgerItem` 数据模型、字段常量、数据库列、账本类型图标和格式化名称。
- 增加账本配置、分类、会话类型、`LedgerHandler`、CRUD、交互式添加和汇总能力。
- 接入账本 session routing、命令路由和 help text，让聊天端可以完成记账、查询、编辑和统计。
- 增加 `old_bill.csv` 一次性账单导入脚本，脚本位于 `plugins/pendo/scripts`。
- 将账本配置中的“美容”分类改为“服务”，并同步导入脚本。

### Pendo 路由、日记和搜索优化

- 将账本编辑命令改为显式字段语法，降低误解析风险。
- 移除账本 payment method 字段，减少早期模型中的冗余属性。
- 用数据驱动的 `COMMAND_META` 简化 Pendo router。
- 改进日记命令体验，并修复日记模板步骤中的 session 写入方式。
- 改进搜索，支持账本、类型分组和更丰富的展示。
- 修复 settings view 命令并补齐缺失开关。

### Core Session 增强

- 增强核心 `Session`，支持类似 dict 的访问方式。
- 增加插件 session cleanup 能力，方便插件在生命周期结束或流程取消时清理会话状态。

## 2026-03-22

### Pendo 多节点事件整理

- 修复 Pendo 多节点事件排序和提醒展示。
- 重构时间工具模块，让事件、提醒、查询和展示共享更一致的时间处理逻辑。
- 删除过期的计划和设计文档，减少历史草案对当前实现的干扰。

## 2026-03-21

### Pendo 复杂度收敛

- 简化 Pendo reminder、event handler、db 和 ai_parser 的复杂度。
- 让提醒、事件处理、数据库访问和 AI 解析之间的职责更清晰。

### QingPet 训练和探索系统

- 增加 QingPet 改进设计 spec、review 修订和实现计划。
- 互动门控提示展示具体原因，并覆盖 `sleep_pet` 场景。
- 取消 recall 对友情点的要求，让召回宠物更直接。
- 增加训练和探索地点配置常量。
- 改进训练和探索系统，加入类型、地点和性格影响。
- 在宠物卡片中展示剩余旅行时间，并更新 train/explore 帮助文本。

## 2026-03-13

### APOD、arxiv_filter 和 xiaoqing_chat 测试修复

- 修复 APOD 解码问题，减少天文图文内容读取失败。
- 更新 arxiv_filter 并继续整理训练代码。
- 统一 xiaoqing_chat goal derivation 逻辑，修复 mock 测试中的错误。
- 修复相关测试，保证天文、训练和聊天模块在重构后继续可测。

## 2026-03-11

### arxiv_filter 训练和推理结构重构

- 重构 arxiv_filter 训练和推理目录结构，让训练数据准备、模型训练和运行时推理边界更清楚。
- 修复 signin 测试，使插件测试与训练代码保持隔离。

## 2026-03-10

### v3.2.0 发布

- 发布 `v3.2.0`。
- 修复 Pendo 事件列表格式，让多节点事件和普通事件的展示更稳定。
- 修复异步 goal state 处理，减少 xiaoqing_chat 目标状态在异步流程中错位的问题。

## 2026-03-04

### Pendo 事件提醒和查询修复

- 确保每个 Pendo 事件在开始时间拥有对应提醒。
- 修复多节点事件 list 过滤逻辑，只有查询范围内存在节点时才展示该事件。
- 动态 SQL 的列名统一加引号，支持与 SQL 保留字同名的字段。

## 2026-03-03

### 本地运行脚本整理

- `run-bot.vbs` 使用相对路径，支持不同本地项目目录。

## 2026-03-02

### 项目迁移和基础 CI

- 将 XiaoQing 迁移为当前 master 仓库，作为后续开发的基线。
- 修复 CI 单元测试路径，统一使用 `tests/`。
- 修复插件标记测试的 CI job，让 plugin-marked tests 能在插件测试任务中执行。
- 更新 README 和项目文档，为迁移后的仓库补齐基础说明。
