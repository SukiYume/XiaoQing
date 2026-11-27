# XiaoQing Life 架构

目标与原则见 [DESIGN.md](DESIGN.md)，功能与配置见 [README.md](README.md)。本文写现在的模块、数据流和约定。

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

定时回调只做同步门控和决策，必须在 Core 60 秒预算内返回；上网本身是 `LifeRuntime.spawn` 登记的后台任务，
`shutdown` 取消并等待，再把存储刷盘。`turn_context` 在事件循环里同步读写内存，不碰磁盘、网络、模型，
它对状态的改动随后由登记的后台任务落盘。

## 模块

看视频有三个入口，共用 `video.VideoReader`，各自占哪份预算由它的 `counter` 决定（见“关键约定”的预算）：自动上网点开的那条（`SessionDeps.video_read`，弹幕最密处 120 秒、4 张截图，占她自己的预算，给别的活动留 12 次调用）、朋友请她看的（`SessionDeps.watch_reader`，占看视频那份预算，由 `watching` 按这份预算今天剩下的挑段，看完整理也占它）、`/life watch`（`video_commands.WatchJob`，按指定区间每 300 秒一段，占她自己的预算，留 3 次给睡前整理；`all` 时用 `stores.FORCED`，不占任何预算，只记 `watch.forced_calls`）。一次阅读给一组区间：字幕整片取一次再按区间筛（`sources.video.captions_in`），截图每 4 张交给 `vision` 描述，没有字幕的区间按 ≤120 秒一段经 `context.capabilities.ai.transcribe` 走 `transcription` 路由（复用全局 AI 注册表、凭据隔离、重试、降级和超时）。`sources.video` 解析 B站元数据、字幕和媒体地址，`sources.media_http` 把经过 `core.safe_http` 校验的 Range 块提供给本机 ffmpeg（每一跳只能在 B站 媒体分发域名里，带 Referer），`core.process_tree` 统一回收解码进程。结果存进 `SourceItem.video`：看了哪几段、字幕、转写、截图描述、缺了什么、`seen`（给聊天和统一记忆的一句话）和 `coverage`（给管理员的逐项范围）。字幕另切成可逐字引用的 `passages`；交给模型时（`digest.video_view`）语音转写按句切成 `a<序号>.<n>` 小段，可以当想讲的那句话和触动她的那句话引用，不当词条和表达的依据。

`/life watch` 经 `video_commands` 同步登记到 `LifeRuntime.task`，后台解析链接和分 P 后逐段读，每段由 `VideoReader.summarize` 把前文摘要与这一段的证据合成滚动摘要，逐段更新同一条经历及任务记录；读完后用最后一段的证据加滚动摘要再整理一次（`watching.digest_watch` → `watching.commit`），写下她第一人称的感受和学到的东西。按秒数读取时预算耗尽或某段读取不完整就停止并保存续看位置；`all` 某段不完整也往下读，一段什么都没取到才停，读到哪了（`next`）和滚动摘要存进经历的 `video`，再发一次不带开始秒的 `all` 由 `WatchJob._unfinished` 找到这条经历，从 `next` 接着读、用同一个 ID 写回（`watching.commit` 对已整理过的经历不再计经历数）。取消、关闭和重启保留已保存内容。手动任务保留本人当前会话的最新记录，状态查询可恢复已保存结果。

模块之间是单向依赖：`session` 按活动分派到 `research` 和 `work_on`；这三者都依赖 `fetching` 和 `activity`，`research` 与 `work_on` 互不导入。

| 模块 | 职责 |
|---|---|
| `main.py` | `init`（同时启动观测站）/ `shutdown` / `handle`（/life）/ `scheduled_tick` / `scheduled_travel` / `turn_context` / `export_memes`；`LifeRuntime` 持有存储、唯一的上网任务与登记的后台任务 |
| `config.py` | `LifeConfig`：读 `config.plugins.xiaoqing_life`，越界钳制，类型错回默认 |
| `days.py` | 她的一天：凌晨 5 点分界的 `day_key` / `life_date`；`episode_day` 按经历时间戳现算；`DAY` |
| `video.py` | 看视频：`VideoReader`（按区间读字幕、截图、转写，预算与留给别的活动的次数）、`plan_windows`（开头 / 大家反应最多的时刻 / 结尾 / 均匀补）、`comment_times`、`seen_text` / `coverage` |
| `video_commands.py` | `/life watch`：后台任务、逐段滚动摘要、检查点、读完后的整理、原会话回送与状态查询 |
| `watch_requests.py` | 朋友请她看的视频：登记（同一个视频不重复）、排队上限、过期、开看 / 看完 / 没看成、回话交出与回执；状态在 `state["watch_requests"]` |
| `watching.py` | `requested_watch` 活动：取材、挑段、读、整理、提交；`digest_watch` / `commit` 与 `/life watch` 共用 |
| `watch_digest.py` | 专门看完一个视频后的提示词与核对：感受、那句原话、触动她的一刻、视频里人物的说话方式（`voice` 类表达）、词条和表达 |
| `resonance.py` | 触动（`resonances`）与心得（`growth`）：记录、保留期；睡前留下的一点和还在的某条说的是一回事就记在那一条上，`times` 是在几个不同的日子留下过，到 2 天是心得（至多 3 条），只有 1 天的是念头（至多 10 条），两边各算上限，30 天没再留下就淡了 |
| `persona_bridge.py` | 读人设卡事实与〔作息〕：此刻在做什么、离睡觉 / 醒来多少分钟；读不到退回 `quiet_hours` |
| `planner.py` | 门控 `gate`、打分 `choose`、话题选择 `choose_topic`、`Decision`；分数与因素写进 `last_decision` |
| `session.py` | 入口 `run_session`、浏览（取材 → 消化 → 提交）、查词、消化提议的开题门槛 |
| `fetching.py` | 取材：热榜、B站搜索、点开条目（详情 / 弹幕 / 热评 / 深读）、按兴趣预选、来源成败 |
| `activity.py` | 一次活动的公共部分：`SessionDeps` / `SessionOutcome`、写经历、学词条 / 表达 / 兴趣、收拾、记时段、记失败、写回强化 |
| `digest.py` | 浏览消化的提示词（外部文本只在 user 消息的 JSON 里）、编号体系 `i1` / `c1.1` / `c1.1.r1` / `d1.1` / `p1.1`、本地核对（含每条经历的那句原话：出处必须在这条内容里、逐字对得上）；经历和开题的 `topics` / `cues` 由 `clean_words` 清洗（截到话题词长度、去掉屏蔽词和重复）；`LEARN_FIELDS` / `LEARN_RULES` 与研究共用，`TOPIC_RULES` 另给专门看视频的整理 |
| `research.py` | 有限步骤的研究：第一轮怎么查（`first_action`）、研究提示词、要点核对（摘录、`is_gap`、`is_rumor`）、每轮提交、空研究与搁置 |
| `threads.py` | 小课题状态机 open → reviewing → done / parked / dropped；笔记、更正、步数 |
| `knowledge.py` | 靠不靠得住：`assess`（同一 UP 主算一个来源；百科 / 维基或两个独立来源才算 verified）、看法类的 `views`、`is_rumor`、`hedge`（没核实的带“还没核实”，看法带“说法不一”） |
| `chat_topics.py` | 群聊话题词：听到（`heard_topics`）→ 睡前挑（`chat_topics`）→ 去看 / 火花（两次之间隔半天以上）；群里没确认意思的说法出现在哪几天（`group_words`），以及她没在公开材料里见过、要从搜索词里去掉的那些 |
| `wind_down.py` | 睡前整理：日记、小课题收获与可信度、核实课题的开与结、后续问题、方法提炼、开作品、挑群聊话题、周记 |
| `lifecycle.py` | 词条 candidate → known → fading → 删除、表达、经历保留与 `is_experience`（研究时读到的条目带 `thread_id`，是小课题的材料，不算经历）、seen、兴趣证据与阶段、抽题权重（`interest_weights`：种子兴趣和 repeated / consistent 的兴趣）、快照（纯函数）。一条内容既喜欢又嫌弃记 `mixed`（半个喜欢）；兴趣按 14 天一期判断又爱又嫌 / 变冷 / 越看越上头；快照在兴趣达到 repeated（隔半天以上的两次上网都刷到）/ consistent 时按固定模板生成“最近常看……”，证据只跨几天时不说“这两周” |
| `reinforce.py` | 自我强化：收获公式、EMA 偏好、来源可靠性、习惯分桶、好奇边界（`frontier_ok` 挡掉泛词和投稿活动标签）、说法的社交反馈；参数见“选活动与自我强化” |
| `methods.py` | 查法：睡前提炼、相近小课题复用、wins / 退役 |
| `works.py` / `work_on.py` | 小作品的数据、核对规则、聊天侧作品行 / 整理作品这一种活动（每次 ≤3 处改动） |
| `dossier.py` | 主题档案：从小课题、作品、经历确定性同步的“来龙去脉”快照；召回与更正行 |
| `memes.py` | 梗图：固定图床下载、vision 判定、sha256 去重落盘（来源 `life:<sha256>`）、淘汰与撤销、分页导出。送去判定的图先由模型挑选，再做确定性预选：点赞不低于该条评论中位数、评论 ≤20 字或没有文字，gif / webp / png 优先于大 jpg，总数受 `max_vision_per_session` 限制 |
| `memory_bridge.py` | 定时检查后把新的经历、日记、查明白的事发布到统一记忆，规则见“与 Core 和聊天的桥” |
| `turn_context.py` | 聊天侧取用：按问法选素材，780 字预算按优先级整段取舍、同一句不说两遍；交出去的条目两小时内看她说起了没有、有没有人接话；规则见“turn_context 取用规则” |
| `stats.py` | 每天的运行计数（只记数，留 14 天），跨日一行汇总，`/life stats`；效果计数（`experience` / `experience.core`、`chat.life_used` / `chat.life_judged` / `chat.life_engaged`、对照 `chat.reply_judged` / `chat.reply_engaged`、`chat.said_ok` / `chat.said_confused`）由写经历的 `activity.count_experiences` 和 `turn_context` 记 |
| `stores.py` | `LifeStore`：内存快照 + 原子 JSON（`write_with_backup`），一把 `asyncio.Lock` 串行写；两份每日预算（`OWN_CALLS` / `WATCH_CALLS`）的 `reserve_llm_call` / `calls_today` / `call_limit`；`done_today` / `mark_done`；查词落空记录；`read_collection` / `life_data_directory` 供观测站和收录命令只读取用 |
| `safety.py` | 外部文本清洗、注入样句、屏蔽词、脏话、摘录核对用的归一化、相似度 |
| `bili_auth.py` | B站扫码登录与凭证（只读，Cookie 只发 `api.bilibili.com`，凭证不进日志 / 状态 / 提示词） |
| `commands.py` | `/life` 子命令文本 |
| `website.py` | 小青观测站：页面、三个只读 JSON 接口（此刻状态、存档、旅行）和静态资源；`live_status` 按人设作息与当前上网时段选场景；`python -m plugins.xiaoqing_life.website` 单独预览 |
| `travel.py` | 旅行明信片：提示词与参考图、经 `codex.travel_postcards` 生成、按日期整日收录为 WebP 与 `entry.json`；`python -m plugins.xiaoqing_life.travel` 手工收录 |
| `site/` | 观测站前端：`index.html`、`assets/station.js`（页面与路由）、`stage.js`（直播间舞台）、`stats-view.js`（统计），首屏正文和样式内嵌在 HTML 中，以及场景与角色图集、字体和随站的首站明信片 |
| `sources/` | `base`（有界 HTTP、条目模型）、`bilibili`、`hotlists`、`watch`（弹幕与最密的时刻）、`deep`（简介全文 / 置顶 / 字幕，字幕全文或均匀取 6 段节选）、`subtitle`（WBI）、`video`（链接与分 P、区间字幕、媒体地址、ffmpeg 截图与切音频）、`media_http`（给 ffmpeg 的本机 Range 入口）、`baike`、`wiki`、`reference`（研究和作品核实共用的查百科 / 维基） |

## 小课题与研究

- **开题**：浏览消化提议，门槛是有 `done_when`、问题类型（`fact` / `practice` / `view`），并且起因是她自己点开、喜欢或又爱又嫌的那条（顺着群聊话题搜来的不算）；
  睡前的后续问题同样要 `done_when` 和类型。两处都和经历一样写 `cues`，核实课题沿用原小课题的。名额 `max_open_threads`，相近的不开。
- **推进**：只由研究循环推进。`planner` 一天只给同一个小课题一次（`last_session_day`），续做的分随距上次进展
  （`updated_at`）的天数涨（`_thread_score`：18 + 14×天数，搁满 3 天 60 封顶），所以隔一两天查一次、最多隔 3 天。
  第一轮怎么查：上次留下且没连着落空的 `next_action` → 问题类型（fact 先 lookup、practice / view 先 search）→
  哪种连着两次落空就换另一种 → 研究行动偏好。
  任何一轮这条路没东西就换另一种查法再试一次。关键词按整词截；百科取最具体的词，维基全部关键词搜不到再只搜它。
- **真进展**：要点要附逐字摘录并经本地核对；“材料没有说明 / 没给出 / 不足以”这类不算要点（`is_gap`），营销谣言材料
  不能当依据（`is_rumor`）。一次研究有真要点记一步，到 `thread_max_steps` 进回看；没有就记空步，连着两次搁置。
  answered → 回看；stuck → 搁置（核实课题已经查到依据时进回看）。搁置 `park_days` 天后可再拿起，搁置两次后再卡住就放弃。
- **收尾**：睡前整理 done 时按收获引用的、支持它的那几条笔记的经历判断可信度（`view` 类记为 `views`，不算查实），写进小课题和“自己查明白的事”（带着小课题的 `cues`）。事实类、只有一个来源的开核实课题
  （`verifies` / `claim` / `claim_basis`，一天一个，名额满了就不开，带上原说法的依据原文）；核实课题 done 时按 verdict 更新原来那条和原小课题，refuted 在原小课题上记更正；做法类的照实说没核实，不自动核实。
  done 的小课题可以提一个后续问题（全天最多 1 个）开成新小课题，带 `parent_id` 和 `depth`（最多 3 层，规划时 +4）。
  “自己查明白的事”引用的经历已核对，保留 `learning_keep_days` 天、上限 100 条；聊到相关话题给 1 条，问“最近学到啥”给 ≤2 条并加一句确定性的成长概括；周记的输入包含本周的 learnings。

## 选活动与自我强化

- **节律**：醒来后 2 小时内续做小课题 +6；作息活动文字含 `anime` 关键词（“刷番”“番”）时按兴趣搜的动画话题 +10，含 `meal` 关键词（“吃饭”等）时刷热榜 +10 且条目减半，含 `no_browse` 关键词（“社 / 活动 / 课 / 实验 / 考试”）时不上网。关键词表是配置项 `activity_affinity`。
- **收获**：每次上网的收获 = 喜欢 − 0.5×不喜欢 + 新确认词条 + 新表达 + 小课题推进 + 梗图，截断到 [−1, 3]；按活动和热榜来源维护 EMA 偏好（α=0.3），进入打分（±8）和来源权重。
- **来源可靠性**：同一来源连续失败 ≥2 次（含 B 站风控）6 小时内权重 ×0.2，之后自动恢复，不重试不绕过。
- **负面证据**：一次 interest_dive 一条喜欢的都没有，给所搜话题记一条 −0.5 的证据（每话题每天一次）。
- **习惯**：按“工作日 / 周末 × 小时”记录收获，形成习惯后这一刻出发的概率在 0.7～1.3 倍之间浮动。
- **朋友请她看的视频**：门控里过了开关、正在上网、睡觉、忙、睡前时段这几关，且作息活动不让上网、当天开看数、看视频那份预算（`WATCH_CALLS`，用完才挡）都允许时，直接选 `requested_watch`，不受当天上网次数、她自己的预算、滚动时长、间隔、失败退避和骰子限制，也不计进 `sessions_today`；聊天侧发来链接、她这会儿就能看时，`turn_context` 当场做一次检查去看。
- **话题从哪来**：interest_dive 的话题 50% 按种子兴趣（配置的 `seed_interests`，代码不读人设卡，要和人设卡的爱好保持一致）、20% 按长出来的兴趣（repeated / consistent；还没有就也按种子）、30% 探索；只刷到过一次的话题不进抽题，热榜和搜索的预选也只认这两类兴趣（`lifecycle.interest_weights`）。
- **好奇边界**：喜欢的经历带来新话题（消化写的话题优先，再加至多 3 个视频标签；≤50 个，排除屏蔽词、已是强兴趣的、太泛的词和 B站投稿活动 / 购物节标签）；研究搜出来的和顺着群聊话题搜来的条目不长好奇边界。interest_dive 的探索部分一半从这个好奇边界抽、一半从探索种子抽；最近 5 次都没探索时 interest_dive +10；热榜预选给与最近 3 天话题不重合的条目一点新鲜感加分。
- **说法的社交反馈**：只评最近 2 小时内推荐过的说法，同一条回复对同一项只评一次（存回复文本的指纹）。ok ≥2 成为口头习惯（推荐冷却减半、优先），confused ≥2 且没有 ok 则 14 天内不再推荐（仍然听得懂）。反馈只从 `turn_context` 请求里按顺序的 `recent` 和 `bot_recent` 在内存里算出，聊天原文不落盘。

## 关键约定

- **证据**：词条与表达只来自外部材料；同一 `item_id` 不重复计作独立来源；新词条要材料里不止一处在用（`digest.voices`：不同评论 / 楼中楼，或弹幕出现多次）；已在收的说法再碰到一次照常记来源。新的、≤8 字的未查实词条进百科待查队列，查不到就保持候选并按期过期。暴力 / 自伤 / 诅咒类说法不收为词条（只检查词条本身）。
  兴趣证据只来自浏览时她自己点开的条目，研究搜出来的和顺着群聊话题搜来的不算（小课题话题每天记一条）；`seen` 里的条目不再消化。
  经历里带 `thread_id` 的是研究时读到的（`lifecycle.is_experience` 为假）：留着给笔记引用和判断可信度，不进近况、日记素材、分享候选、统一记忆和观测站足迹。
  经历的 `cues`（朋友聊到什么时她会想起这条，至多 6 个）由消化、研究和专门看视频的整理在同一次调用里写下，小课题的由开题和睡前的后续问题写下；触动带着它那条经历的，查明白的事带着它那个小课题的。`cues` 只在 `turn_context` 对话题时用：不记兴趣证据、不长好奇边界、不进搜索词、不发布到统一记忆、不在观测站展示、不写进给聊天的文本行。没有 `cues` 的旧记录按空的读。
- **她的一天**：凌晨 5 点分界。预算计数、睡前整理、日记日期、周记（周一凌晨仍算周日）、“昨天 / 前天”都按它；
  经历上不另存日子，按时间戳现算。一天只做一次的事记在 `state.done_on`（wind_down / followup / method / verify）。
- **预算**：先 `reserve_llm_call`（计数 +1 并落盘）再调用模型；失败不退还。每日预算有两份，计数各在 `state` 里，
  跨日一起清零：`OWN_CALLS`（`llm_calls_today`，上限 `max_llm_calls_per_day`）给她自己的上网、自动上网时看视频、睡前
  整理和 `/life watch` 按秒数的区间，`WATCH_CALLS`（`watch_llm_calls_today`，上限 `max_watch_llm_calls_per_day`）给朋友
  请她看的视频和看完的整理；`FORCED`（`/life watch … all`）不计当天数、不受上限限制。每次调用另在当天统计里按预算记一笔
  （`llm_calls` / `watch.llm_calls` / `watch.forced_calls`）。查词（百科）不调模型。
- **休息**：没有候选或门控不满足时只更新 `last_decision`，不写经历。
- **失败**：所有来源失败、模型未配置 / 失败 / 输出读不懂，本次不产生经历和学习结果；`last_failure_at` 触发退避。
- **群聊话题**：话题词由统一记忆整理时记下（只认群友自己说的话，标了伤心事、吵架、私事的不给），聊天只在群聊转交；life 侧 `is_private` 不是明确的 false 一律
  不收；搜索词只来自她睡前写的，原话题词不直接发给外部网站，搜索词里含群里说法（`chat_topics.private_words`：`group_words` 里、不在她词条里的）的词会去掉。
  聊天交来的 `unknown_terms` 只记词本身和出现在哪几天（`state.group_words`，30 天，至多 200 个），两天以上都出现过才进百科待查队列。
- **话题上网**：睡前她挑 0–2 个自己也想去网上看看的公开话题并写下搜索词，谁的私事、工作、学业、身体、感情不挑；之后按兴趣上网时一半概率去搜它（+4，每个只看一次，两次之间隔半天以上），刚挑出来的让下一次上网不用掷骰子；搜到的经历记下是因为哪个话题去搜的（话题搜不到、退回热门榜刷到的不记）。搜来的经历不记兴趣证据、不开小课题、不长好奇边界，也不因为没看到喜欢的记负面证据。
- **日志**：logger 是 `plugins.xiaoqing_life.<模块>`，按事件名搜索：`decision`（选了什么、`reason_code`）、`session`（一次活动的结果与条数）、`wind_down`（睡前整理）、`research.round`（研究的每一轮）、`source.failed`（某个来源失败及 `reason_code`）、`daily_summary`（跨日时记前一天的计数，放在 `counts.<项>` 下）。只记名称、数量、原因码和错误类型，不记外部原文。

## 与 Core 和聊天的桥

`memory_bridge.py` 在每次定时检查后把游标（`state.memory_cursor`）之后的新经历（研究时读到的不发）、日记和查明白的事写成 `memory.record` 的笔记操作（`episode` / `self.diary` / `world.learning`，键是经历 ID、`diary:<日期>`、查明白的事的 ID），分批提交，全部成功才把游标移到这一刻。一次上网或睡前整理还在跑时游标不动：它稍后写下的条目带的是它开始时的时间，可能不晚于这一刻；这时已经写下的照发，下一次按同样的键再发一遍，记忆更新同一条。插件清单在 `uses_services` 里声明 `memory.record`。

`life.turn_context`、`life.export_memes` 在 `core/models.py` 的服务契约中声明：只有 `xiaoqing_life` 能导出、只有
`xiaoqing_chat` 能调用；`core/capabilities.py:LifeContextService` 只校验载荷和返回类型是映射，字段由两边约定：

| 方向 | 字段 |
|---|---|
| 聊天 → life（`mode=reply`） | `text`、`recent`、`bot_recent`、`is_private`、`unknown_terms`（本群没确认的黑话）、`topics`（仅群聊）、`video_links`（私聊或明确对她说的消息里的 B站 视频，至多 1 个）与 `followup`（聊天侧看完会去回话）、`watch_ids`（这个会话之前请她看、还没说完的请求编号） |
| life → 聊天 | `life_lines`（这一轮相关的素材，没有就是空）、`shown_keys`（`life_lines` 里给了细节的经历、查明白的事和日记的键，和发布到统一记忆时的键一致）、`heart_notes`（生效的心得，有就每轮都给，聊天侧单独一段并进生活块）、`slang_notes`、`expression_hint`、`episode_ids`、`term_keys`、`verified_terms`（百科查实的说法，聊天回写黑话库）、`watch`（这一轮链接的登记结果 `{id, status}`：`status` 是 `now`、休息原因、`pending`、`full` 或 `watched`）、`watch_told`（对方正问起、这一轮当场说了的请求编号） |
| 聊天 → life（`mode=followups`） | 取看完或没看成、还没说给对方的请求；返回 `followups`：每个有 `id`、`status`、`line`（回话材料）。交出去后等回执，30 分钟没收到再给，最多三次 |
| 聊天 → life（`mode=told`） | `told_ids`：回话发出了，或对方先问起、她当场说了；之后不再给 |
| 聊天 → life（`mode=proactive`） | `exclude_ids`（已经说过的）、群聊另带 `is_private=false` 和 `topics`（这个群还记着的话题词，只用来认出哪些经历是这个群聊到才去搜的，不计入“听到”） |
| life → 聊天（`mode=proactive`） | `share_candidates`：每件有 `episode_id`（经历 ID、`resonance:<ID>`、`learning:<ID>` 或 `work:<ID>:<日期>`）、`line`、`topics`、`heard_here` |
| `mode=probe` | `{"version":1,"online_life":true}`；插件关闭或不在时是 `None`。xiaoqing_chat 据此在每日生活小事的生成说明里加一条：网上刷到的具体视频和帖子另有真实记录，这里不写 |

`codex.travel_postcards` 同样在服务契约中声明：只有 `codex` 能导出、只有 `xiaoqing_life` 能调用，Core 只把 `capabilities.travel_postcards` 签发给定时任务的系统主体。`scheduled_travel` 只登记后台任务，等待 Codex 的时间不占上网和聊天的执行通道；当天已有明信片、上一次绘制还没结束或插件正在关闭时直接返回。

### turn_context 取用规则

- **按问法选素材**：问近况给今天的日记或经历和在查的小课题；问这周给周记 / 近几天日记和快照；问最近迷上什么给快照；问等会 / 今晚 / 明天干嘛给今天剩下的作息时段（≤3 个）和小课题的下一步，标明只是打算；要链接 / 问哪个视频给标题、UP 主和链接（链接只在这时给）；追问她刚提到的那个视频给它的简介摘要。被追问“后来怎么样了”时召回话题对得上的主题档案（明说是她查的那件事时，对不上也取最近活跃的那份），问“怎么查的”时给 1 条方法；作品行和查明白的事也按问法选入。问法的正则只认指向那件事的说法（“链接”“视频叫啥”“最近在刷啥”），“地址”“发一下”“有意思的”“收获”“这周末”“进展”单独出现不算；提到过去（`_PAST_RE`）只放宽已有选择的时间窗，明说昨天 / 前天只在问她近况时才按那天取，单独出现不会给出近况。
- **预算与去重**：780 字预算按优先级整段取舍，同一句不说两遍；交出去的经历、查明白的事和日记的键记进 `shown_keys`。
- **话题对不对得上**（`_relevance`，经历、小课题、查明白的事、触动和兴趣走向共用）：素材的文字和这句话加前两句有两处以上字面重合（字符二元组，去掉“这个”“觉得”这类常用组合），或者它的词里有一个（归一化后 ≥2 字）原样出现在话里，就算对上。文字是：经历的标题和话题，小课题的标题和起因，查明白的事的话题和收获，触动的感觉、标题、原因、想学的、想带走的和话题，兴趣走向的话题；词是：经历的话题和 `cues`，小课题、查明白的事和触动的 `cues`，兴趣走向的话题。`cues` 不拆成二元组，原样出现才算；她自己的感想不算进来。
- **经历**：只取她自己刷到的（`is_experience`），研究时读到的由小课题那一行代表。话题对不对得上按上一条，不看她的感想。只给一条时带完整简介、那句原话和在这条底下学到的说法（“这条底下大家在说「X」”）。经历的话题对得上请求里这个会话的话题词，才写“听群里在聊才去搜的”；在别的群和私聊里它只是她自己看到的一条内容。
- **说法**：给听懂的和可以用的说法，本群黑话块已经解释过的不再解释；另有表达提示；百科查实的说法放进 `verified_terms`，聊天侧回写黑话库。
- **说明文字**：注入的说明只交代“这是什么、拿来干什么”和唯一的硬边界“事实照记录”（谁做的、看到了多少），不堆叠形式要求，其余交给她自己判断；块末一句：这些是依据，不是要讲的清单，打算和做完分开说，兴趣变了要前后都有记录才算。
- **朋友请她看的视频**（优先级最高）：这一轮发来的链接写清她现在能不能看（`planner.watch_readiness`：有空就“已经点开开始看了”，否则按休息原因说什么时候看），并提醒没看之前别说得像看过；这几天专门看过同一个视频就给那条经历的细节。这个会话之前的请求给进度；看完或没看成的给回话材料，对方没问起时注明她会单独去说。
- **触动与心得**：触动带着她自己说的感觉（`emotion`），代码不区分是哪种感觉。说起一条带触动的经历时连同那一刻的原文、什么感觉、为什么、想学的和想带走的一起给；话题对得上（她的感觉也算进话题），或对方问她近况时给一次一周内的触动，分数相同时新的优先，对方问的是不是这种感觉由聊天侧判断（6 小时内同一条不再给）。生效的心得（在不同的两天都留下过的，至多 3 条）每轮都单独放进 `heart_notes`，不在 `life_lines` 里、不占它的预算，注明那是她现在待人的样子，对得上时体现在怎么接话、不用说出来；只留下过一天的念头不给。主动开口的候选里，两天内的经历那一行带着触动她的一刻，过了两天、一周内想分享的触动单独给一件（`resonance:<ID>`）。
- **效果计数**：交出去的经历、小课题（以及分享候选和看完视频的回话里的经历）记进 `state.shown`（键、标题、时间，两小时），之后的请求里她的回复出现标题里连着 4 个字算一次 `chat.life_used`（她用自己的话转述时记不上，是下限）。她的每条回复在之后有人开口时判一次（`judge_replies`）：她那句之后、她下一句之前别人说的话和她那句有两处以上字面重合算有人接话，计 `chat.reply_judged` / `chat.reply_engaged`；这条回复说起了 `shown` 里的条目时，同一个结果给这些条目各计一次 `chat.life_judged` / `chat.life_engaged`。每个条目只计一次；判过的回复把文本指纹（`reinforce.fingerprint`）记进 `state.judged_replies`（至多 200 条），之后几轮还在最近对话里的不再判，一模一样的回复也只判第一次。这一轮 `life_lines` 非空计 `chat.life`，给了心得计 `chat.heart`。用过的说法的社交反馈每天计 `chat.said_ok` / `chat.said_confused`。
- **分享候选**（`mode=proactive`）：至多 6 件，调用方给的 `exclude_ids` 不再给。两天内可说的经历（研究时读到的不算）按“这个会话聊到才去搜的 > 标了想分享 > 记下了原话 > 喜欢”排序，再加上一周内想分享的触动（`resonance:<ID>`，它的经历已在候选里时不另给）、三天内刚查明白的事和刚更新的作品。每条经历一行：标题、UP 主、讲了什么、那句原话和链接；记下了原话的只带她的态度，不带当时那句感想，话怎么说留给开口的时候。

## 验证

全部测试离线：假 HTTP、假模型，不访问真实网络。`tests/plugins/xiaoqing_life/`：按模块的测试（`test_planner`、`test_research`、`test_digest`、`test_turn_context`……）、
研究的取向与门槛（`test_research_direction.py`）、对照 dafeiyu 的话题与知识门控（`test_friends_topics_and_knowledge.py`）、
活动比例（`test_planner_mix.py`）、14 天与 23 天可控时钟模拟、看视频的读取与 `/life watch`（`test_video.py`）、
朋友请她看与触动心得（`test_watch_requests.py`；聊天侧在 `tests/plugins/xiaoqing_chat/test_xiaoqing_chat_watch_requests.py`）。

### 真实端点回放

`python -m scripts.chat_eval life`（代码在 `scripts/chat_eval/plugin_runs.py`）在隔离数据目录（默认 `work/xiaoqing_life/<时间戳>/`）里用真实端点和真实模型跑一次活动，打印取材、模型原始 JSON、被本地核对丢弃的条目及原因和落盘结果，并写 `result.json`。它只读 `config/config.json` 与 `secrets.json`；`--routes-from xiaoqing_chat` 在内存里复用该插件的 `reasoning` / `vision` 路由。其余参数有 `--thread`、`--kind`、`--done-when`、`--chat-topic`、`--bili-credential`。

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

触动和心得进到回复里的效果用聊天评测看：`python -m scripts.chat_eval run --suite ol_resonance_p --driver inproc`（预置两次不同感觉的触动和一条心得：朋友难过时心得只体现在她怎么接话，问到哪种感觉就照实讲对应的那一刻，无关的闲聊里都不出现）。

B 站的排行、搜索接口会间歇性触发风控（`-352` / HTTP 412），此时该来源按失败处理并换其它来源，不要高频重试。
