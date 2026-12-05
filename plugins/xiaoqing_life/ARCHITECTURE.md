# XiaoQing Life 架构

小青上网的一次完整过程是：定时任务先看现在能不能上网，再选择活动；后台读取内容并让模型整理；程序核对来源，最后保存经历和学到的内容。聊天时，聊天插件只取得和当前话题有关的部分。

本文说明数据来源、持久化、故障处理与模块间的调用。部署配置见[使用说明](README.md)。

## 数据流

```mermaid
flowchart TD
    SCH["Core scheduler\n(*/15 min)"] --> TICK["scheduled_tick\n跨日结转 + 无模型选活动"]
    TICK -->|"rest"| REST["只写 last_decision"]
    TICK -->|"wind_down"| WD["睡前整理\n(1 次 reasoning)"]
    TICK -->|"其余活动 (单飞)"| RUN["session.run_session\n按活动分派并记统计"]
    RUN -->|"hot_scroll\ninterest_dive"| HS["fetching -> digest\nactivity -> 开课题"]
    RUN -->|"term_lookup"| TL["百科查词\n查实入 known"]
    RUN -->|"thread_continue"| TC["research\n行动 -> 整理 -> 核对"]
    RUN -->|"work_on"| WO["work_on\n读条目 -> 核对改动"]
    RUN -->|"requested_watch"| RW["watching -> video\nwatch_digest -> 提交"]
    CHAT["chat.reply_plan\n话题 / 黑话 / 视频"] <-->|"life.turn_context"| CTX["返回经历 / 词条\n表达 / 追看状态"]
    FU["life_followups\n(每 5 分钟)"] -->|"mode=followups"| FRES["起草发回原会话\n确认后 mode=told"]
```

图中的“单飞”表示同一时间只运行一个上网任务。

- Core 给定时检查最多 60 秒。检查时用 `LifeRuntime.spawn` 登记后台活动，随后返回。没有合适的活动时，只保存 `last_decision`。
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

`sources.video` 读取 B 站视频信息、字幕和媒体地址。`sources.media_http` 把通过 `core.bounded_http` 检查的 Range 块提供给本机 ffmpeg；每次跳转只能去允许的 B 站媒体地址，并带上 Referer。`core.process_tree` 负责停止和清理 ffmpeg 进程。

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
| `planner.py` | `gate` 检查能否上网，`choose` 根据待办、配额和可用来源选择活动；`Decision` 记录选择、原因和参数 |
| `session.py` | 从 `run_session` 开始执行活动，包括浏览、查词、保存内容，以及检查模型建议的课题是否够资格 |
| `fetching.py` | 读取热榜、搜索 B 站，以及获取视频详情、弹幕、热评和深读内容；根据兴趣先选内容，并记录来源是否成功 |
| `activity.py` | 各种活动共用的保存工作：`SessionDeps` / `SessionOutcome`、经历、词条、表达、兴趣、清理、活动时间、失败，以及以后选择活动的依据 |
| `digest.py` | 浏览内容的提示词，外部文字只放在用户消息的 JSON 里。使用 `i1` / `c1.1` / `c1.1.r1` / `d1.1` / `p1.1` 编号，并在本地检查经历的原话是否来自对应内容；`topics` 和 `cues` 由 `clean_words` 去掉屏蔽词和重复项并限制长度。`LEARN_FIELDS` / `LEARN_RULES` 也供研究使用，`TOPIC_RULES` 供单独整理视频使用 |
| `research.py` | 从一次探索中取得有出处的资料，核对引文并保存课题记录 |
| `threads.py` | 管理小课题的状态、笔记、更正和已查次数：open → reviewing → done / parked / dropped |
| `knowledge.py` | 判断来源是否可靠。`assess` 把同一 UP 主算成一个来源，百科、维基或两个独立来源算 verified；看法类标为 `views`。`is_rumor` 排除谣言写法，`hedge` 注明没有核实或说法不一 |
| `chat_topics.py` | 依次处理群聊话题：听到 `heard_topics`，睡前挑选 `chat_topics`，再去看；两次查看至少隔半天。刚选出的话题可以让下一次上网跳过随机选择。也记录没有确认的说法出现在哪些日期（`group_words`），并找出不能放进搜索词的说法 |
| `wind_down.py` | 睡前写日记，总结课题和来源，开始或结束核实课题，提出后续问题，整理查法，选择新作品和朋友的话题。周日另写周记 |
| `lifecycle.py` | 管理词条 candidate → known → fading → 删除、表达、经历保留与 `is_experience`，也管理看过的内容、兴趣证据和变化。`is_experience` 排除带 `thread_id` 的课题资料；`interest_weights` 返回种子兴趣和已稳定的兴趣；快照由纯函数按固定规则生成，见下方[兴趣和快照](#兴趣和快照) |
| `reinforce.py` | 记录外部来源成功、失败和恢复时间 |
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

### 探索和收束

`research.run` 在预算内选择来源并读取资料。只有实际返回的材料可以作为引文依据。读取失败或没有可核对的要点时，课题仍可继续。模型调用使用每日计数，课题进展、夜间总结和作品均按既有存储格式写入。

## 活动选择

`planner` 结合当前作息、待处理请求、来源可用性和剩余配额选择活动。朋友请求的视频使用独立预算。日常活动使用自己的每日时长与次数限制。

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

有新条目且每批均获记忆服务确认时，游标前移到本次检查的时间。整批失败或部分条目被拒收时，游标保留原值。下次按稳定键重试，已成功的笔记沿用原记录。

一次上网或睡前整理还没结束时，也不移动游标。它们稍后保存的内容可能使用开始时的时间，如果现在移动，就会漏掉。已经完成的内容可以先提交，下次再提交一遍，不会重复。`plugin.json` 通过 `uses_services` 声明 `memory.record`。

### 与聊天交换什么

梗图同步用数值游标依次读取上架和撤销记录。同一时刻的变化也各有独立位置。一页最多含 10 张图和 100 条撤销，`has_more` 表示还有待同步的记录。缺失的本地图片占一个分页位置，仅成功读取的图片计入最近导出时间。

Core 在 `core/models.py` 中规定，只有 `xiaoqing_life` 可以提供 `life.turn_context` 和 `life.export_memes`，只有 `xiaoqing_chat` 可以调用。`core/context.py:bind_scoped_service` 校验请求和返回的数据类型。两个插件约定以下字段。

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

生活服务为当前请求选取可见的近期经历、活动、作品或有来源的研究记录。资料保留原有时间和会话归属，观看请求沿用请求方与回执边界。聊天的主动分享使用同一服务声明。


## 设计依据

活动选择、跨日课题的完成条件、来源复核和联系时机借鉴 dafeiyu。群内未知词的观察与查证参考 self_learning。话题发现与重复内容识别参考 bilibili_ai_bot。

比较最近 14 天的 `chat.life_engaged / chat.life_judged` 与 `chat.reply_engaged / chat.reply_judged`，可以观察使用生活素材的回复和全部回复分别有多少收到后续互动。两组分母均有观测时才计算比例。

## 验证

在仓库根目录运行下面的测试。它们使用临时数据目录与合成 HTTP、模型响应，验证来源处理、单次探索与收束、视频请求和记忆范围。

```bash
python -m pytest tests/plugins/xiaoqing_life tests/core/test_app_life_capabilities.py tests/plugins/xiaoqing_chat/test_xiaoqing_chat_watch_requests.py -q
```

B 站排行和搜索有时返回 `-352` 或 HTTP 412。插件记录来源失败，并可使用其他可用来源。
