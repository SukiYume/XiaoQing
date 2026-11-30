# XiaoQing Life 架构

小青上网的一次完整过程是：定时任务先看现在能不能上网，再选择活动；后台读取内容并让模型整理；程序核对来源，最后保存经历和学到的内容。聊天时，聊天插件只取得和当前话题有关的部分。

下面说明数据从哪里来、由谁保存，以及失败后怎样处理。想先了解功能和配置，请看[使用说明](README.md)；想知道为什么这样设计，请看[设计取舍](DESIGN.md)。

## 数据流

```text
Core scheduler ── */15 min ──► main.scheduled_tick（没开启或正在关闭时不碰任何状态）
                                 │ _decide：跨日时记 daily_summary → roll_day → 播种子兴趣
                                 │ planner.decide（无模型）：开关 / 作息 / 预算 / 间隔 / 骰子 → 打分 → softmax 选活动
                                 ▼
                               rest：只写 last_decision        wind_down：睡前整理（1 次 reasoning）
                                 │ 其余
                                 ▼ 登记的后台任务（单飞，shutdown 取消）
                               session.run_session ─► _start（记时段、决策）→ 按活动分派 → stats.record_session
                                 ├─ hot_scroll / interest_dive ─► fetching（取材）→ seen 过滤 → digest（1 次 reasoning）
                                 │                                → activity（写经历、学说法、记兴趣、收拾、记时段）
                                 │                                → 消化提议的小课题过门槛就开（session.worth_opening）
                                 ├─ term_lookup  ─► 百科卡片：查实的说法 known，查不到的 30 天内不再排队
                                 ├─ thread_continue ─► research（每轮：行动 → 1 次 reasoning → 本地核对 → 立即提交）
                                 ├─ work_on ─► work_on（读待核实条目 → 1 次 reasoning → 核对改动 → 提交）
                                 └─ requested_watch ─► watching（解析分 P → 弹幕 / 热评 / 简介 → 按预算挑段 → video 读字幕、
                                                       截图、转写 → watch_digest 1 次 reasoning → 提交经历、说法、触动）

xiaoqing_chat.reply_plan ─► 群聊话题词（统一记忆给的）、本群没确认 / 已经解释过的黑话、
                           对她说的消息里的视频链接、这个会话之前请她看的请求编号 ─► life.turn_context
                               ◄─ life_lines + shown_keys / heart_notes / slang_notes / expression_hint / verified_terms（回写黑话库）
                                  / watch（登记的请求编号）/ watch_told（她当场说了的）
xiaoqing_chat.life_followups（每 5 分钟，她醒着时）─► life.turn_context(mode=followups) ◄─ 回话材料
                               ─► 起草、自检、发回请她看的那个会话 ─► 投递确认后 mode=told
```

图中的“单飞”表示同一时间只运行一个上网任务。

- Core 给定时检查最多 60 秒。检查时不等待整次上网结束，而是把活动交给 `LifeRuntime.spawn` 登记的后台任务。没有合适的活动时，只保存 `last_decision`。
- 插件关闭时，`shutdown` 会取消后台任务并等它们停止，再保存数据。
- `turn_context` 只在内存中选择内容，不读取磁盘、网络或模型。如果它改变了状态，之后由后台任务保存。

## 模块

### 看视频怎样共用

三个看视频的入口都使用 `video.VideoReader`，这样字幕、截图、语音转写和次数限制保持一致。每次使用哪份模型调用次数，由它的 `counter` 决定：

| 入口 | 看哪部分 | 使用哪份模型调用次数 |
|---|---|---|
| 小青自己点开：`SessionDeps.video_read` | 弹幕最密集处 120 秒，没有弹幕时从头开始，截取 4 张图 | 小青自己的次数，给其他活动留 12 次 |
| 朋友请她看：`SessionDeps.watch_reader` | `watching` 按剩余次数选择几段 | 看视频的次数，看完整理也使用这一份 |
| `/life watch`：`video_commands.WatchJob` | 指定的时间，每段最多 300 秒 | 小青自己的次数，给睡前整理留 3 次。使用 `all` 时通过 `stores.FORCED` 不占用任何一份次数，只计 `watch.forced_calls` |

`VideoReader` 收到要看的时间段后，依次处理：

1. 字幕只完整读取一次，再由 `sources.video.captions_in` 找出各段所需的内容。
2. 截图每 4 张一起交给 `vision` 描述。
3. 没有字幕，或字幕因为太长被截断时，把语音切成每段不超过 120 秒，通过 `context.capabilities.ai.transcribe` 使用 `transcription` 路由。它使用全局 AI 配置中的密钥保护、重试、备用模型和时间限制。

`sources.video` 读取 B 站视频信息、字幕和媒体地址。`sources.media_http` 把通过 `core.safe_http` 检查的 Range 块提供给本机 ffmpeg；每次跳转只能去允许的 B 站媒体地址，并带上 Referer。`core.process_tree` 负责停止和清理 ffmpeg 进程。

结果保存在 `SourceItem.video`，包括看了哪几段、字幕、转写、截图描述和缺少的内容。`seen` 是给聊天和统一记忆使用的一句话，`coverage` 是给管理员看的实际读取范围。

字幕还会分成可以逐字引用的 `passages`。`digest.video_view` 把语音转写按句子分成 `a<序号>.<n>`。转写可以引用为想讲或触动小青的话，但不能作为词条或表达的依据。

`/life watch` 还要支持分段保存和继续读取：

- `video_commands` 收到命令时先同步登记到 `LifeRuntime.task`，确保不能同时开始另一次任务。然后在后台解析链接和分 P，并逐段读取。
- 每段结束后，`VideoReader.summarize` 把前文摘要与这一段合成新摘要，再更新同一条经历和任务记录。
- 读完后，用最后一段的内容和前面的摘要再整理一次，写下小青自己的感受和学到的东西。这里依次使用 `watching.digest_watch` 和 `watching.commit`。
- 按秒数读取时，次数用完或某一段没有完整读取，就保存停止的位置。使用 `all` 时，只要有部分内容就继续；完全没有取得内容时才停止。
- `all` 的停止位置 `next` 和摘要保存在经历的 `video` 中。再次发不带开始秒的 `all` 时，`WatchJob._unfinished` 会找到这条经历，从 `next` 开始继续，并写回同一个 ID。`watching.commit` 不会把它再次计为新经历。

取消、关闭或重启时，保留已经保存的内容。程序会记住发起人在当前会话最近一次读取的记录，所以重新启动后仍能查询结果。

### 各模块负责什么

各模块的依赖方向固定。`session` 根据选出的活动调用 `research` 或 `work_on`；这三个模块都使用 `fetching` 和 `activity`。`research` 和 `work_on` 互不导入。

| 模块 | 职责 |
|---|---|
| `main.py` | `init`（同时启动观测站）、`shutdown`、`/life` 的 `handle`、定时的 `scheduled_tick` 和 `scheduled_travel`、`turn_context`、`export_memes`；`LifeRuntime` 保存存储、唯一的上网任务和登记的后台任务 |
| `config.py` | `LifeConfig` 读取 `config.plugins.xiaoqing_life`。超出范围的值取边界，类型不对时使用默认值 |
| `days.py` | 计算小青从凌晨 5 点开始的一天，包括 `day_key` 和 `life_date`；`episode_day` 根据经历的时间戳计算日期；还提供 `DAY` |
| `video.py` | 读取视频。`VideoReader` 按时间读取字幕、截图和语音，控制模型次数，并给其他活动预留次数；`plan_windows` 选择开头、大家反应最多的时刻、结尾和其他位置；还提供 `comment_times`、`seen_text` 和 `coverage` |
| `video_commands.py` | `/life watch` 的后台任务、逐段摘要和保存、读完后的整理、发送结果和查询状态；重置时取消并清除对应会话的任务和记录，`WatchJob.forgotten` 防止收尾时写回 |
| `watch_requests.py` | 登记朋友请她看的视频，避免重复；管理排队数量、过期、开始、看完和失败，以及给聊天的回复和确认。状态保存在 `state["watch_requests"]` |
| `watching.py` | 执行 `requested_watch` 活动：取得资料，选择时间段，读取、整理和保存。`digest_watch` 和 `commit` 也供 `/life watch` 使用 |
| `watch_digest.py` | 看完一个视频后的提示词和检查。整理感受、原话、触动、视频人物的说话方式（`voice` 类表达）、词条和表达 |
| `resonance.py` | 保存触动（`resonances`）和心得（`growth`）。睡前留下的内容如果和之前的是同一个意思，就更新原记录。`times` 是在几个不同日期留下过，达到 2 天成为心得，只有 1 天仍是念头。心得至多 3 条、念头至多 10 条，分别限制；30 天没有再次留下就淡忘 |
| `persona_bridge.py` | 读取人设卡事实和〔作息〕，判断现在在做什么、离睡觉或醒来多久。读不到时使用 `quiet_hours` |
| `planner.py` | `gate` 检查能否上网，`choose` 给活动打分，`choose_topic` 选择话题；`Decision` 把分数和原因保存到 `last_decision` |
| `session.py` | 从 `run_session` 开始执行活动，包括浏览、查词、保存内容，以及检查模型建议的课题是否够资格 |
| `fetching.py` | 读取热榜、搜索 B 站，以及获取视频详情、弹幕、热评和深读内容；根据兴趣先选内容，并记录来源是否成功 |
| `activity.py` | 各种活动共用的保存工作：`SessionDeps` / `SessionOutcome`、经历、词条、表达、兴趣、清理、活动时间、失败，以及以后选择活动的依据 |
| `digest.py` | 浏览内容的提示词，外部文字只放在用户消息的 JSON 里。使用 `i1` / `c1.1` / `c1.1.r1` / `d1.1` / `p1.1` 编号，并在本地检查经历的原话是否来自对应内容；`topics` 和 `cues` 由 `clean_words` 去掉屏蔽词和重复项并限制长度。`LEARN_FIELDS` / `LEARN_RULES` 也供研究使用，`TOPIC_RULES` 供单独整理视频使用 |
| `research.py` | 按固定轮数研究问题：选择第一种查法（`first_action`），生成提示词，检查要点的原文、空内容（`is_gap`）和谣言（`is_rumor`），每轮保存结果，处理空研究和搁置 |
| `threads.py` | 管理小课题的状态、笔记、更正和已查次数：open → reviewing → done / parked / dropped |
| `knowledge.py` | 判断来源是否可靠。`assess` 把同一 UP 主算成一个来源，百科、维基或两个独立来源算 verified；看法类标为 `views`。`is_rumor` 排除谣言写法，`hedge` 注明没有核实或说法不一 |
| `chat_topics.py` | 依次处理群聊话题：听到 `heard_topics`，睡前挑选 `chat_topics`，再去看；两次查看至少隔半天。刚选出的话题可以让下一次上网跳过随机选择。也记录没有确认的说法出现在哪些日期（`group_words`），并找出不能放进搜索词的说法 |
| `wind_down.py` | 睡前写日记，总结课题和来源，开始或结束核实课题，提出后续问题，整理查法，选择新作品和朋友的话题。周日另写周记 |
| `lifecycle.py` | 管理词条 candidate → known → fading → 删除、表达、经历保留与 `is_experience`，也管理看过的内容、兴趣证据和变化。`is_experience` 排除带 `thread_id` 的课题资料；`interest_weights` 返回种子兴趣和已稳定的兴趣；快照由纯函数按固定规则生成，见下方[兴趣和快照](#兴趣和快照) |
| `reinforce.py` | 根据每次收获更新 EMA 偏好，记录来源是否稳定、每个时段的习惯、新话题和说法反馈。`frontier_ok` 排除宽泛词和投稿活动标签，数值见[选活动与自我强化](#选活动与自我强化) |
| `methods.py` | 睡前总结查法，供相近的小课题使用，记录 `wins`，停用没有帮助的方法 |
| `works.py` / `work_on.py` | 保存小作品、检查改动、为聊天提供作品；执行整理作品的活动，每次至多修改 3 处 |
| `dossier.py` | 根据小课题、作品和经历按固定规则更新主题档案，供以后查找和更正 |
| `memes.py` | 从固定图片服务器下载梗图，用 vision 判断是否安全，再以 sha256 去重保存；来源记为 `life:<sha256>`。还处理数量过多、撤销和分页导出。送给 vision 前，先由模型选择，再按固定规则检查：点赞不低于该内容评论的中位数，评论不超过 20 字或没有文字；优先选择 gif、webp 和 png，再考虑大的 jpg。总数受 `max_vision_per_session` 限制 |
| `memory_bridge.py` | 定时检查后，把新经历、日记和查明白的事写进统一记忆，规则见“与 Core 和聊天的桥” |
| `turn_context.py` | 按问题选择聊天内容，最多使用 780 字，按重要程度选完整的段落，避免重复。两小时内还会看小青是否使用了这些内容，以及有没有人接话。规则见“turn_context 取用规则” |
| `stats.py` | 按天记录次数，保留 14 天，供 `/life stats` 查看；到新的一天时写一条汇总日志。`activity.count_experiences` 和 `turn_context` 记录使用效果：`experience` / `experience.core`、`chat.life_used` / `chat.life_judged` / `chat.life_engaged`，以及对照的 `chat.reply_judged` / `chat.reply_engaged` 和 `chat.said_ok` / `chat.said_confused` |
| `stores.py` | `LifeStore` 保存内存数据，并用 `write_with_backup` 写 JSON 文件；一把 `asyncio.Lock` 让写入按顺序进行，调用被取消时也会等写盘线程结束再放锁。重置会强制重写 `state.json` 和备份。它管理两份每日次数（`OWN_CALLS` / `WATCH_CALLS`）的 `reserve_llm_call` / `calls_today` / `call_limit`，并用 `done_today` / `mark_done` 记录当天是否已做，也记录查不到的词。`read_collection` / `life_data_directory` 让观测站只读数据，也帮助网站和收录命令找到数据目录 |
| `safety.py` | 清理外部文字，识别模型指令、屏蔽词和脏话；统一原文的写法并检查相似内容 |
| `bili_auth.py` | B 站扫码登录和只读凭证。Cookie 只发给 `api.bilibili.com`，凭证不写进日志、状态或提示词 |
| `commands.py` | 生成 `/life` 各子命令的文字 |
| `website.py` | 观测站的页面、三个只读 JSON 接口（现在的状态、历史内容和旅行）和静态资源。`live_status` 根据人设作息和当前活动选择场景；也支持用 `python -m plugins.xiaoqing_life.website` 单独预览 |
| `travel.py` | 旅行明信片的提示词和参考图。通过 `codex.travel_postcards` 生成图片，再按天保存为 WebP 和 `entry.json`；也支持用 `python -m plugins.xiaoqing_life.travel` 手工添加 |
| `site/` | 观测站前端：`index.html`、`assets/station.js`（页面和路由）、`stage.js`（直播间）、`stats-view.js`（统计），以及页面文字、样式、场景、角色、字体和随插件附带的明信片 |
| `sources/` | 读取各种来源：`base`（限制 HTTP 内容和内容格式）、`bilibili`、`hotlists`、`watch`（弹幕和最密集的时刻）、`deep`（完整简介、置顶，以及全部字幕或均匀取出的 6 段）、`subtitle`（WBI）、`video`（链接、分 P、指定时间的字幕、媒体地址、ffmpeg 截图和切音频）、`media_http`（为 ffmpeg 提供本机 Range 入口）、`baike`、`wiki`，以及研究和作品共同使用的 `reference` |

## 小课题与研究

一个问题要先符合开题要求，再通过研究得到有原文支持的结果，最后在睡前决定是否算查明白。

### 开题

日常浏览只提出新课题。小青必须自己点开并喜欢，或者又喜欢又讨厌这条内容。顺着群聊话题搜来的内容不能用来开题。新课题需要：

- `done_when`：弄明白到什么程度才算完成。
- 问题类型：`fact`（事实）、`practice`（做法）或 `view`（看法）。
- `cues`：以后朋友聊到什么时会想起它。普通课题和后续问题都会记录，核实课题沿用原课题的内容。

睡前的后续问题也要有 `done_when` 和类型。同时进行的数量由 `max_open_threads` 限制。如果已有相近的活动课题，就不再新建。

### 推进

只有研究流程能继续课题。`planner` 用 `last_session_day` 确保同一个课题一天只查一次。`_thread_score` 根据 `updated_at` 到现在的天数打分：18 + 14 × 天数，3 天后达到 60 分，不再增加。因此通常隔一两天再查，最长隔 3 天。

第一种查法按下面的顺序选择：

1. 使用上次留下、且没有连续失败的 `next_action`。
2. 没有时按问题类型选择：事实先 lookup，做法和看法先 search。
3. 同一种方法连续两次没有找到资料，就换另一种。
4. 最后参考以往哪种研究方法更有帮助。

任意一轮找不到内容时，再用另一种查法试一次。关键词按完整的词截短。查百科使用最具体的词。查维基时，如果用全部关键词找不到，就再只搜索最具体的那个。

### 怎样算有进展

每条要点必须逐字引用资料，并通过本地检查：

- “材料没有说明 / 没给出 / 不足以”由 `is_gap` 排除，不算要点。
- 营销和谣言由 `is_rumor` 排除，不能当依据。
- 一次研究得到真正的要点，就增加一步。达到 `thread_max_steps` 后，进入回看。
- 没有得到要点，就记录一次空研究。连续两次后搁置。

每轮研究的状态会这样改变课题：

| 状态 | 怎么处理 |
|---|---|
| answered | 有可用要点时，进入回看 |
| stuck | 搁置；核实课题如果已经找到依据，则进入回看 |

搁置 `park_days` 天后可以继续。已经搁置两次后再次卡住，就放弃。

### 收尾

睡前将课题标为 done 时，根据收获引用的笔记和经历判断结果。`view` 类型记为 `views`，不会算查实。结果同时保存到小课题和“自己查明白的事”，并带上小课题的 `cues`。

如果事实类结果只有一个来源，就开一个核实课题，并保存原说法和依据。它使用 `verifies` / `claim` / `claim_basis`。每天最多开 1 个，课题数量达到上限时不打开。核实后：

- 能确认，就更新原课题和收获。
- 证实说错，也就是 refuted，就更正原课题和收获，并记下更正。
- 仍不能确认，就保持没有核实。

做法类问题只标明没有核实，不自动打开核实课题。

每天最多从一个完成的课题提出 1 个后续问题。新课题通过 `parent_id` 记录来源，并用 `depth` 记录层数，最多 3 层；选择活动时额外加 4 分。

“自己查明白的事”只引用核对过的经历，保留 `learning_keep_days` 天，最多 100 条。聊到有关内容时给 1 条；问“最近学到啥”时给 1–2 条，再加一句按固定规则写出的成长总结。周记也使用本周的 learnings。

## 选活动与自我强化

每次允许上网后，`planner` 会给可用活动打分，再根据分数随机选择，不需要模型。完整的检查顺序见 [README 的作息与节奏](README.md#-作息与节奏)，下面说明怎样改变选择。

### 活动和来源

- 醒来两小时内，继续课题加 6 分。
- 作息包含 `anime` 关键词“刷番”或“番”时，按兴趣搜索加 10 分，也更可能选择动画话题。包含“吃饭”“午饭”“晚饭”或“早饭”等 `meal` 关键词时，热榜加 10 分，内容数量减半。包含“社”“活动”“课”“实验”或“考试”等 `no_browse` 关键词时不上网。关键词由 `activity_affinity` 设置。
- 每次收获 = 喜欢 − 0.5 × 不喜欢 + 新确认词条 + 新表达 + 小课题进展 + 梗图，限制在 [−1, 3]。每种活动和热榜来源用 EMA 偏好（α = 0.3）保存过去的结果：它逐步更新平均值，不保存每次的原始结果。活动分数最多因此增加或减少 8 分，也会改变来源的选择权重。
- 同一来源连续失败至少 2 次，包括 B 站限制访问，6 小时内权重乘以 0.2，之后自动恢复。程序不会重试或绕过限制。
- 按兴趣搜索 `interest_dive` 时，如果一条喜欢的都没有，所搜话题得到一次 −0.5 的记录。同一话题每天只记录一次。
- 按“工作日 / 周末 × 小时”保存收获。形成习惯后，这个时段上网的概率可以在原来的 0.7–1.3 倍之间变化。

### 话题和朋友请求

**朋友请她看的视频优先。** 通过插件开关、当前任务、睡觉、忙和睡前时段的检查后，如果作息允许，且当天还能开始看视频，`planner` 直接选择 `requested_watch`。它使用 `WATCH_CALLS` 这份次数，不受自己的模型次数、当天上网次数、最近上网时长、间隔、失败等待和随机选择限制，也不增加 `sessions_today`。`WATCH_CALLS` 用完时才会阻止它。如果聊天收到链接时她正好有空，`turn_context` 会立即做一次检查并开始。

**按兴趣搜索 `interest_dive` 的话题。** 50% 来自 `seed_interests`，20% 来自后来形成的 repeated / consistent 兴趣，30% 用来探索。还没有后来的兴趣时，第二部分也使用核心兴趣。代码不会读取人设卡，所以 `seed_interests` 要和人设卡的爱好保持一致。只看到过一次的话题不参加选择。热榜和搜索的预选内容，也只使用核心兴趣和已经稳定的兴趣，由 `lifecycle.interest_weights` 计算。

**怎样发现新方向。** 喜欢的内容会带来新话题。先使用整理时写下的话题，再使用最多 3 个视频标签，总数不超过 50。屏蔽词、已有强兴趣、宽泛词、B 站投稿活动和购物节标签都会去掉。查课题和群聊话题得到的内容也不加入。按兴趣搜索时，探索部分一半来自这些新方向，一半来自固定的探索方向。最近 5 次都没有探索时，`interest_dive` 加 10 分。热榜选择还会给最近 3 天没有看过的话题一点加分。

### 说法反馈

只检查最近 2 小时内推荐过的说法。同一条回复对同一个说法只判断一次，并用回复文字的指纹避免重复：

- 得到至少 2 次认同时，它成为口头习惯。推荐间隔减半，也会优先推荐。
- 至少 2 次没听懂、没有认同时，14 天内不再推荐，但仍能听懂。

反馈来自 `turn_context` 请求中的 `recent` 和 `bot_recent`，按对话顺序在内存中计算，不保存聊天原文。

### 兴趣和快照

同时喜欢和讨厌一条内容时，标为 `mixed`，相当于半个喜欢。程序主要以 14 天为一段，比较最近两段来判断越来越喜欢或渐渐没兴趣；判断又喜欢又讨厌时，查看最近 21 天。

如果相隔半天以上的两次上网都有喜欢的内容，兴趣成为 repeated；更长时间里持续有兴趣时，成为 consistent。达到这两个阶段后，按固定文字写一份“最近常看……”快照，不调用模型。记录只包含几天时不写“这两周”。如果大多来自查课题，就写“一直在查……”。

## 关键约定

### 证据和词条

- 词条和表达只能来自外部材料。同一个 `item_id` 不能算作两个来源。新词条至少要有两处使用，由 `digest.voices` 统计不同评论或楼中楼，也会统计重复出现的弹幕。已经收下的词条再次出现时，照常记录来源。
- 新词条如果不超过 8 个字，又没有查实，就加入百科待查队列。查不到时保持候选，按时间清理。
- 词条还可以通过两种方式变成 known：见过两个来源，或者一次至少有三处使用。百科查实不是唯一条件。
- 检查词条本身。如果含有暴力、自伤或诅咒内容，就不收下。
- 兴趣证据来自小青自己点开的内容。研究和朋友话题带来的内容不直接算兴趣。小课题自己的话题每天可以记一次证据。`seen` 中已经看过的内容不再交给模型整理。

### 经历和 `cues`

`thread_id` 表示一条经历是研究资料，`lifecycle.is_experience` 会返回假。它仍然留下，供课题笔记引用和判断来源，但不用于近况、日记、主动分享、统一记忆或观测站足迹。

每条经历最多有 6 个 `cues`，记录朋友聊到什么时会让小青想起它。浏览、研究和专门整理视频时，在同一次模型调用中写下。小课题的 `cues` 由开题和睡前的后续问题写下。触动使用对应经历的 `cues`，查明白的事使用课题的 `cues`。

`cues` 只帮助 `turn_context` 匹配话题，不会：

- 成为兴趣证据，或带来新方向。
- 放进搜索词或统一记忆。
- 显示在观测站，或写进交给聊天的文字。

旧记录没有 `cues` 时，按空列表使用。

### 时间和调用次数

小青的一天从凌晨 5 点开始。次数、睡前整理、日记日期，以及“昨天 / 前天”都按它计算，所以周一凌晨仍可写周日的周记。经历只保存时间戳，需要日期时现算。一天只做一次的事，记录在 `state.done_on` 的 wind_down、followup、method 和 verify 中。

每次调用模型前，先用 `reserve_llm_call` 把次数加 1 并保存。调用失败也不退回。两份每日次数都会在新的一天清零：

| 用途 | 保存的内容 | 上限 |
|---|---|---|
| `OWN_CALLS`：小青自己的上网、自动看视频、睡前整理，以及按秒数使用 `/life watch` | `llm_calls_today` | `max_llm_calls_per_day` |
| `WATCH_CALLS`：看朋友请她看的视频，以及看完后的整理 | `watch_llm_calls_today` | `max_watch_llm_calls_per_day` |
| `FORCED`：`/life watch … all` | 不计入当天次数 | 没有上限 |

三种调用还会分别记入当天的 `llm_calls`、`watch.llm_calls` 和 `watch.forced_calls`。查百科不调用模型。

### 休息和失败

没有活动可选，或者检查不允许上网时，只更新 `last_decision`，不写经历。

所有来源失败，模型没有配置、调用失败，或输出读不懂时，不产生经历或学习结果。程序记录 `last_failure_at`，过一段时间再试。看朋友的视频失败时，只把这个请求标为失败，不会让小青自己的上网等待更久。

### 朋友的话题和未知词

统一记忆整理群友自己的话，生成话题词。伤心事、吵架和私事会带标记，不提供给 life。聊天只在群聊中转交，life 只接受 `is_private` 明确为 false 的请求。

睡前，小青从中选择 0–2 个自己也想看的公开话题，并写搜索词，不选私事、工作、学业、身体或感情。话题词和其他整理材料会发给模型服务，但话题词不会直接发给搜索网站。`chat_topics.private_words` 找出在 `group_words` 中、却没有出现在小青词条里的说法，并从搜索词中去掉。

以后按兴趣上网时，有一半机会选择朋友的话题，加 4 分，每个只看一次，两次至少隔半天。刚选出来时，下一次上网可以跳过随机选择。搜到的经历会写明来自哪个话题。如果没有搜到，改看热榜得到的内容就不写。它们不增加兴趣、课题或新方向，也不会因为没有喜欢的内容减少这个话题的分数。

聊天提供的 `unknown_terms` 只保存词本身和出现日期，放在 `state.group_words` 中，保留 30 天，最多 200 个。至少两天都出现过，才加入百科待查队列。

### 日志

日志名称是 `plugins.xiaoqing_life.<模块>`，可以用事件名查找：

- `decision`：选择了什么活动，以及 `reason_code`。
- `session` 和 `wind_down`：一次活动或睡前整理的结果和数量。
- `research.round`：每轮研究。
- `source.failed`：哪个来源失败，以及 `reason_code`。
- `daily_summary`：到新的一天时，把前一天的次数记在 `counts.<项>` 下。

日志只记录名称、数量、原因代码和错误类型，不保存外部原文。

## 与 Core 和聊天的桥

### 保存到统一记忆

每次定时检查后，`memory_bridge.py` 从 `state.memory_cursor` 继续，把新的经历、日记和查明白的事通过 `memory.record` 写成笔记。查课题时读到的内容不会写入。三种笔记的类型和固定键是：

| 内容 | 笔记类型 | 键 |
|---|---|---|
| 经历 | `episode` | 经历 ID |
| 日记 | `self.diary` | `diary:<日期>` |
| 查明白的事 | `world.learning` | 查明白的事的 ID |

每批全部保存成功后，才把游标移到本次检查的时间。如果其中一批失败，下次会用相同的键再次提交；记忆插件只更新原来的笔记。

一次上网或睡前整理还没结束时，也不移动游标。它们稍后保存的内容可能使用开始时的时间，如果现在移动，就会漏掉。已经完成的内容可以先提交，下次再提交一遍，不会重复。`plugin.json` 通过 `uses_services` 声明 `memory.record`。

### 与聊天交换什么

Core 在 `core/models.py` 中规定，只有 `xiaoqing_life` 可以提供 `life.turn_context` 和 `life.export_memes`，只有 `xiaoqing_chat` 可以调用。`core/capabilities.py:LifeContextService` 只检查数据是不是 JSON 对象，具体字段由两个插件约定：

| 方向 | 字段 |
|---|---|
| 聊天 → life（`mode=reply`） | `text`、`recent`、`bot_recent`、`is_private`；`unknown_terms` 是本群没确认的黑话；`topics` 只在群聊提供；`video_links` 来自私聊或明确对她说的消息，最多 1 个，`followup` 表示看完后聊天会回复；`watch_ids` 是这个会话请她看、还没说完的视频编号 |
| life → 聊天 | `life_lines` 是相关内容，没有时为空；`shown_keys` 是这次给出细节的经历、查明白的事和日记的键，与提交给统一记忆时相同；`heart_notes` 是已成立的心得，只要有就每轮提供，聊天单独加进生活内容。还返回 `slang_notes`、`expression_hint`、`episode_ids` 和 `term_keys`。`verified_terms` 是百科查实的说法，由聊天写回黑话库；`watch` 是这次链接的结果 `{id, status}`，`status` 可能是 `now`、休息原因、`pending`、`full` 或 `watched`；`watch_told` 是对方刚问起、这一轮当场回答的视频编号 |
| 聊天 → life（`mode=followups`） | 取回看完或没有看成、还没有告诉对方的视频。返回 `followups`，每项有 `id`、`status` 和用于回复的 `line`。交出去后，如果 30 分钟没有确认，就再次提供，最多三次 |
| 聊天 → life（`mode=told`） | `told_ids` 表示回复已经发出，或对方先问时已经当场回答，之后不再提供 |
| 聊天 → life（`mode=proactive`） | `exclude_ids` 是已经说过的内容。群聊还提供 `is_private=false` 和 `topics`，只用来认出哪些经历是因为本群才去看的，不再记成“听到” |
| life → 聊天（`mode=proactive`） | `share_candidates`，每项有 `episode_id`（经历 ID、`resonance:<ID>`、`learning:<ID>` 或 `work:<ID>:<日期>`）、`line`、`topics` 和 `heard_here` |
| `mode=probe` | 返回 `{"version":1,"online_life":true}`。插件关闭或没有安装时返回 `None`。`xiaoqing_chat` 据此在生成每日小事时加上一条：网上看过的具体视频和帖子已有真实记录，不再编写 |

### 旅行服务

Core 还规定，只有 `codex` 能提供 `codex.travel_postcards`，只有 `xiaoqing_life` 能使用。Core 只把 `capabilities.travel_postcards` 提供给定时任务的系统主体，也就是不代表任何用户的身份。

`scheduled_travel` 把绘图交给单独的后台任务，不占用上网和聊天的执行通道。当天已经有明信片、上一次还没完成，或插件正在关闭时，不会开始新的绘图。

### turn_context 取用规则

这一步只从已经保存的内容里选择，不调用模型。下面从用户的问题开始，说明取什么、怎么避免重复和怎么检查效果。

#### 按问法选内容

| 对方问什么 | 给什么 |
|---|---|
| 近况 | 今天的日记或经历，以及正在查的课题 |
| 这一周 | 周记、最近的日记和快照 |
| 最近迷上什么 | 快照 |
| 等会、今晚或明天做什么 | 今天剩下的作息，最多 3 个时间段，再加课题的下一步。都标为打算 |
| 要链接，或问是哪个视频 | 标题、UP 主和链接。只有这时才给链接 |
| 刚才说的视频讲了什么 | 它的内容摘要 |
| 后来怎么样了 | 话题对得上的主题档案。明确在问小青查过的事时，如果没有对上，就取最近还在处理的一份 |
| 怎么查的 | 最多 1 条方法 |

作品和查明白的事也按问题选择。程序只认能明确指向它们的说法，例如“链接”“视频叫啥”或“最近在刷啥”。单独的“地址”“发一下”“有意思的”“收获”“这周末”“进展”都不算。`_PAST_RE` 识别的过去时间，只能扩大已经选中的内容范围；单独出现时不会给出近况。只有问她近况时，明确说的昨天或前天才用来选择那一天。

#### 怎样判断话题相关

经历、小课题、查明白的事、触动和兴趣变化都使用 `_relevance`。它用对方这句话和前两句进行比较，满足下面任意一项就算对上：

- 两处以上文字重合。程序每次比较连续两个字，忽略“这个”“觉得”等常用组合。
- 某个词经过统一写法后至少有 2 个字，并且原样出现在对方的话里。

| 内容类型 | 用来比较的文字 | 可以原样匹配的词 |
|---|---|---|
| 经历 | 标题和话题 | 话题和 `cues` |
| 小课题 | 标题和开题原因 | `cues` |
| 查明白的事 | 话题和收获 | `cues` |
| 触动 | 感觉、标题、原因、想学的、想带走的和话题 | `cues` |
| 兴趣变化 | 话题 | 话题 |

`cues` 必须整个词原样出现，不拆成两个字比较。也不用小青写的感想判断经历是否相关，因为类似“挺有意思”的话很容易和其他聊天重合。

#### 内容怎样给聊天

**字数和重复。** 生活内容最多 780 字，按重要程度选择完整的一段，重复的句子只给一次。程序把交给聊天的经历、查明白的事和日记写进 `shown_keys`，避免自我页再次提到它们。

**经历。** 只使用 `is_experience` 判断为小青自己看过的内容。查课题的资料由对应课题说明。只给一条时，完整提供简介、那句原话，以及在这条内容里学到的说法，也就是“这条底下大家在说「X」”。如果经历的话题符合当前会话，就可以写“听群里在聊才去搜的”。在其他群或私聊里，它只是小青自己看过的内容。

**说法。** 提供需要听懂的说法，以及可以使用的说法。本群已经解释过的黑话不再解释，还会提供表达建议。百科确认过的说法放进 `verified_terms`，由聊天写回黑话库。

**给模型的说明。** 写清这些内容是什么、可以怎么用，并要求“事实照记录”，包括谁做了什么、实际看到了多少。其余由模型判断。最后还会说明：这是供参考的内容，不要逐条照念；打算和已经完成的事分开说；只有前后都有记录，才能说兴趣发生了变化。

**朋友请她看的视频。** 它的优先级最高。收到链接时，`planner.watch_readiness` 先告诉聊天小青现在能不能看。有空时说“已经点开开始看了”；不能看时，根据原因说明什么时候看。程序还会提醒，没看之前不能说得像看过。如果这几天已经专门看过，就使用那条经历的细节。会话之前请求的视频会显示进度。看完或没有看成时，提供回复内容；对方没有问起时，注明小青会单独去告诉他。

**触动与心得。** 触动保存小青自己说的感觉 `emotion`，代码不会只支持某一种感觉。说起有触动的经历时，同时提供那一刻的原话、感觉、原因，以及她想学的和想带走的东西。

- 如果话题对得上，其中也包括感觉，就选择一次触动。对方问近况时，从一周内的触动中选择。相关程度相同时，优先用新的。同一次触动 6 小时内不再给；对方是否在问同一种感觉，由聊天判断。
- 在两天里都留下的想法，会成为最多 3 条生效的心得。它们每轮都放在单独的 `heart_notes` 中，不占 `life_lines` 的字数，也不在这部分内容里。程序会注明，心得用于帮助小青回答，不必说出来。只留下一天的念头不会给聊天。
- 主动分享时，最近两天的经历会直接带上触动。过了两天、但还在一周内并想分享的触动，单独作为 `resonance:<ID>` 提供。

#### 怎样检查使用效果

`state.shown` 会记录交给聊天的经历和小课题，也记录主动分享和看完视频后的回复中的经历。它保存键、标题和时间，两小时后删除。

1. 如果小青的回复连续使用标题里的 4 个字，就记一次 `chat.life_used`。换一种说法时可能记不上，所以它是最少次数。
2. 每条回复在之后有人说话时，`judge_replies` 只判断一次。它查看小青这句话之后、下一句话之前，别人说的内容；如果有两处以上文字重合，就算有人接话。
3. 把每条回复计入 `chat.reply_judged`，有人接话时再计入 `chat.reply_engaged`。
4. 如果这条回复提到了 `shown` 中的内容，就用同样的结果为每一项增加 `chat.life_judged` / `chat.life_engaged`。每项内容也只计算一次。

程序把判断过的回复指纹存进 `state.judged_replies`，由 `reinforce.fingerprint` 生成，最多 200 条。之后再次看到同一条时不会重复判断，完全相同的回复也只算第一次。

这一轮 `life_lines` 不为空时，计入 `chat.life`；提供心得时，计入 `chat.heart`。每天的说法反馈记在 `chat.said_ok` / `chat.said_confused`。

#### 选择可以主动分享的内容

`mode=proactive` 最多返回 6 件，跳过 `exclude_ids`。先从两天内的经历中选择，不包括研究资料，依次优先考虑：

1. 因为当前会话聊过才去看的。
2. 小青标为想分享的。
3. 保存了原话的。
4. 小青喜欢的。

然后再加入一周内想分享的触动、三天内查明白的事和刚更新的作品。触动的经历已经在前面时，不再单独给 `resonance:<ID>`。每条经历提供标题、UP 主、内容、原话和链接。有原话时，只带小青喜欢或不喜欢等态度，不带当时的感想，具体怎么说由主动开口时决定。

## 验证

所有自动测试都使用假的 HTTP 响应和模型，不访问网络。你可以在 `tests/plugins/xiaoqing_life/` 找到：

- 各个模块的测试，例如 `test_planner`、`test_research`、`test_digest` 和 `test_turn_context`。
- 研究选择和要求：`test_research_direction.py`。
- 与参考项目的做法进行比较，包括群聊话题和知识可靠性：`test_friends_topics_and_knowledge.py`。
- 活动比例：`test_planner_mix.py`，以及使用固定时间的 14 天和 23 天模拟。
- 视频和 `/life watch`：`test_video.py`。
- 朋友请她看视频、触动和心得：`test_watch_requests.py`。聊天侧测试在 `tests/plugins/xiaoqing_chat/test_xiaoqing_chat_watch_requests.py`。

### 真实端点回放

真实来源和模型可能与测试不同。你可以运行 `python -m scripts.chat_eval life`，执行一次活动并查看每一步结果。代码在 `scripts/chat_eval/plugin_runs.py`。默认把数据保存在 `work/xiaoqing_life/<时间戳>/`，与正在运行的小青分开。

程序会读取 `config/config.json` 和 `secrets.json`，但不修改它们。它会打印取得的资料、模型返回的 JSON、没有通过检查的内容及原因，以及最后保存了什么，并写一份 `result.json`。使用 `--routes-from xiaoqing_chat` 时，只在这次运行中使用聊天插件的 `reasoning` 和 `vision` 路由，不会改配置。

下面是浏览、睡前整理、研究、作品和视频的例子。还可以使用 `--thread`、`--kind`、`--done-when`、`--chat-topic` 和 `--bili-credential`：

```bash
python -m scripts.chat_eval life --activity hot_scroll --routes-from xiaoqing_chat
python -m scripts.chat_eval life --activity interest_dive --query 天文摄影 --routes-from xiaoqing_chat --data-dir work/xiaoqing_life/x
python -m scripts.chat_eval life --activity wind_down --advance-minutes 15 --routes-from xiaoqing_chat --data-dir work/xiaoqing_life/x
python -m scripts.chat_eval life --no-ai --activity hot_scroll   # 只看取材
python -m scripts.chat_eval life --activity thread_continue --thread "猎户座怎么拍" --routes-from xiaoqing_chat   # 研究循环，逐轮打印行动、原始 JSON 与核对结果
python -m scripts.chat_eval life --activity work_on --routes-from xiaoqing_chat --data-dir work/xiaoqing_life/x   # 整理已有的作品
python -m scripts.chat_eval life --activity thread_continue --thread "…" --bili-credential 凭证文件.json   # 只读复制凭证到隔离目录验证字幕，不打印内容
python -m scripts.chat_eval life --activity requested_watch --link https://www.bilibili.com/video/BV1Poyaz8Ep4/   # 当作朋友请她看：挑段、读、整理，打印看了哪几段、感受、触动和回话材料
```

要检查触动和心得会怎样影响聊天，运行：

```bash
python -m scripts.chat_eval run --suite ol_resonance_p --driver inproc
```

这组评测会先放入两次感觉不同的触动和一条心得。朋友难过时，心得只影响小青怎样接话。问到某种感觉时，她要讲对应的真实时刻。其他闲聊不提起它们。

B 站的排行和搜索偶尔会限制访问，返回 `-352` 或 HTTP 412。程序会把这次来源标为失败，并使用其他来源。不要频繁重试。
