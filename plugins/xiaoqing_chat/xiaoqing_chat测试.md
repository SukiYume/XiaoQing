# ✅ xiaoqing_chat 上线验收指南

本文面向测试人员与发布维护者，提供一套可重复执行的 `xiaoqing_chat` 上线验收流程。验收覆盖自动化测试、OneBot 入口、命令参数、群聊参与、多模态、记忆、AI route、安全、并发和关闭生命周期。

---

## ✅ 验收结论

发布门禁同时满足以下条件：

1. 专项自动化测试全部通过。
2. `/xc` 命令的正常、边界、权限和错误输入全部符合 Manifest。
3. OneBot 消息段与真实群聊剧本通过。
4. 远程模型、媒体、记忆和投递提交链路通过。
5. 日志、配置、数据隔离、并发和关闭检查通过。
6. 报告包含环境、范围、证据、缺陷和最终结论。

任何 P0 或 P1 缺陷都将门禁状态置为失败。P2 缺陷需要明确发布处置与复测证据。

---

## ✅ 测试环境

每轮验收记录以下信息：

- Git commit 与工作区状态。
- Python 版本与依赖安装结果。
- OneBot 实现、版本、HTTP/WS 地址和测试 Bot QQ。
- 测试群号、管理员账号和普通成员账号。
- AI provider、model profile、route 顺序和模态。
- `plugins/xiaoqing_chat/config/xiaoqing_config.json` 哈希。
- 测试开始时间、结束时间和报告目录。

使用专用测试群、测试账号与隔离数据目录。运行前复制配置，运行后核对配置逐字节恢复、secrets 哈希稳定、端口释放和测试数据目录归属。

报告目录采用：

```text
test_reports/runs/plugins/xiaoqing_chat/<RUN_ID>/
```

`RUN_ID` 建议使用 UTC 时间与 Git 短哈希，例如 `20260807T120000Z-a1b2c3d`。

---

## 📌 第一阶段：静态与自动化门禁

### 代码与配置校验

```bash
python -m compileall -q plugins/xiaoqing_chat
python -m pytest -q tests/plugins/xiaoqing_chat
```

上面的 `pytest` 使用隔离目录、模型替身和受控任务，不访问真实模型和 QQ。按领域分布如下：

| 领域 | 测试模块 | 覆盖内容 |
|---|---|---|
| 命令与权限 | `test_xiaoqing_chat_commands.py`、`test_xiaoqing_chat_provider_scope.py`、`test_xiaoqing_chat_review_lifecycle.py`、`test_xiaoqing_chat_qq.py` | `/xc` 全部子命令、别名、参数错误、群管理员与 Bot 管理员权限、会话与全局模型覆盖、复盘会话 ID；`/qq` 看其他会话的记录与图片、去别的会话说话并记成她的发言、查群和成员、撤回、调用 OneBot 动作及各自的失败回报 |
| 召唤与参与 | `test_xiaoqing_chat_planning_participation.py`、`test_xiaoqing_chat_reply_gate.py`、`test_xiaoqing_chat_group_addressing.py`、`test_xiaoqing_delivery_limiter_frequency.py`、`test_xiaoqing_chat_humanlike_delivery.py`、`test_xiaoqing_chat_follow_ups.py`、`test_xiaoqing_chat_name_call.py` | 消息受众、共指上下文、点名他人、低信息消息、频控、生成配额、收尾与邀请的规划判断、称呼与时区、同一个人连发几条时的让出与带话、只喊一声名字时的预设短应答 |
| 规划与目标 | `test_xiaoqing_chat_goal_reset.py`、`test_xiaoqing_planning_scoring.py`、`test_xiaoqing_chat_conversation_boundaries.py`、`test_xiaoqing_chat_planner_memory.py` | PFC 动作、目标同步、长空档切换、Heartflow 打分、规划器提示词与 JSON 解析、规划器看到说话人和群的记忆且一轮只取一次 |
| 生成 | `test_xiaoqing_prompt_builder.py`、`test_xiaoqing_chat_reply_generation*.py`、`test_xiaoqing_chat_generation_boundaries.py`、`test_bot_name_injection.py`、`test_xiaoqing_chat_llm_gateway.py` | 提示词结构、名字注入、上下文超限重建、复核超时降级、模型输出的 JSON 解析、网关与公开错误 |
| 审查 | `test_reply_checker.py`、`test_reply_checker_grounding.py`、`test_reply_checker_risk_mode.py`、`test_reply_checker_social_boundaries.py`、`test_xiaoqing_chat_reply_completion.py` | 本地规则（复读、近似照搬、连续发言、凭空经历）、语义审查各轴、证据契约、`always` / `risk` 模式、人设（坚持真人身份）、缺图话术、定向重写与兜底 |
| 说话的样子 | `test_xiaoqing_chat_style_rhythm.py`、`test_xiaoqing_chat_requested_length.py`、`test_xiaoqing_chat_persona_card.py` | 装饰与表情的节奏、句尾垃圾词清理、心里的盘算不说出口、长内容分条与整篇成品、明确篇幅要求、采样默认值、人设卡按标记分给聊天 / agent / 规划 / 审查 |
| 生活连续性 | `test_xiaoqing_chat_life.py`、`test_xiaoqing_chat_daily_life.py`、`test_xiaoqing_chat_proactive_life.py`、`test_xiaoqing_chat_proactive_material.py`、`test_xiaoqing_chat_online_life.py`、`test_xiaoqing_chat_life_memes.py`、`test_xiaoqing_chat_life_signals.py` | 作息、收尾沉默、自我陈述、未完话头、自己的一天、主动开口与私聊主动联系（跟着账本开关走、预算、间隔、对方此刻忙、到期素材的放行、节律、到期的承诺、久没聊时的轻松候选、附图和表情包、高优素材唤醒的检查与防抖）、主动开口的素材（推送全文与配图、前几次说过的话和有没有人接、账本递来的素材进起草和自检、说出后和有人接时报回账本，账本用真的 `xiaoqing_companion`）、网上生活接入与降级、私聊回复并进的定时任务和账本给的对方此刻状态（只取摘要前三行，超时、报错、关着时回复上下文不变，群里不取）、梗图导入、交给网上生活的话题词和已解释的说法、自我页与网上生活同一件事只说一遍（`test_xiaoqing_chat_online_life_dedupe.py`，三个插件都用真的） |
| Agent 交接 | `test_xiaoqing_chat_agent_bridge.py` | 判断与生成并行、接手与回退、当轮回复的回执与记录、连发消息合成一句请求、已被回答的反问不发 |
| 投递与生命周期 | `test_xiaoqing_chat_turn_lifecycle.py`、`test_xiaoqing_chat_bubble_delivery.py`、`test_xiaoqing_reply_payload.py`、`test_xiaoqing_chat_shutdown.py`、`test_xiaoqing_chat_background_tasks.py`、`test_xiaoqing_chat_task_*.py` | 投递确认后提交、过期丢弃、回滚、分批、后台任务创建失败与去重、关闭等待 |
| 媒体 | `test_xiaoqing_chat_media_*.py`、`test_xiaoqing_chat_emoji_library.py` | 消息段解析、来源与 OneBot 补取、大小/像素/帧数上限、视觉重试与降级、摘要缓存、表情库、出站标记 |
| 记忆与存储 | `test_xiaoqing_chat_memory_*.py`、`test_xiaoqing_chat_vector_store_validation.py`、`test_xiaoqing_chat_atomic_readers.py`、`test_xiaoqing_chat_store_base_helpers.py`、`test_xiaoqing_chat_cache_consistency.py`、`test_xiaoqing_chat_review_store.py` | 原子读写、备份恢复、损坏输入、并发保存、重置竞态、向量索引一致性、缓存过期；推给统一记忆的队列不丢不重、失败重推、重置换代（`test_xiaoqing_chat_memory_client.py`） |
| 表达学习 | `test_xiaoqing_chat_expression_store_persistence.py`、`test_xiaoqing_expression_retry_reflection.py`、`test_xiaoqing_chat_meme_learning.py` | 表达与黑话的增量合并、反思重试、本群词义优先、明确更正、学习期间重置 |
| 隔离与隐私 | `test_xiaoqing_chat_knowledge_scope.py`、`test_xiaoqing_log_privacy.py` | 知识库只给管理员批准的内容、日志脱敏、敏感投递跳过、重置后旧任务失效、行动历史上限；记忆的跨会话隔离在 `tests/plugins/xiaoqing_memory/test_scopes.py` |
| 配置与运行时 | `test_xiaoqing_chat_runtime_hardening.py`、`test_xiaoqing_chat_cache_lifetimes.py` | 配置校验与加载失败回退、热加载、缓存生命周期 |
| 回复耗时 | `test_xiaoqing_chat_reply_latency.py` | 本轮阅读与生成并行且材料与审查内阅读一致、重写复用、材料变化重读、失败不复用、审查超时保留阅读、`risk` 模式不预读、发送前延迟扣除已用时间 |
| 评测脚本 | `tests/tooling/test_chat_eval.py` | 聊天评测的剧本、事件构造、规则与门禁、校准阈值和子进程回收 |

插件契约测试（日志脱敏、调用参数与签名一致性）位于 `tests/plugins/contracts`，建议一起运行：

```bash
python -m pytest tests/plugins/xiaoqing_chat tests/plugins/contracts -q
```

### 项目级 UAT 计划

先生成计划并确认阶段、端口和输出目录，`--plan-only` 不运行任何阶段：

```bash
python scripts/run_full_uat.py \
  --plan-only \
  --include-chat-quality \
  --matrix-plugins xiaoqing_chat
```

执行插件命令矩阵、Core 压测和静态门禁：

```bash
python scripts/run_full_uat.py \
  --matrix-plugins xiaoqing_chat \
  --output test_reports/runs/project/<RUN_ID>
```

不带下面两个开关时，不会执行消耗模型额度的聊天质量测试，也不会接入外部服务。需要时增加：

- `--include-chat-quality`：追加聊天质量门禁，另起一个隔离的 `main.py` 调真实模型，会产生费用；内容和通过标准见第六阶段“聊天评测”。
- `--include-external`：外部 AI 与网络服务纳入验收，需要同时提供 `--scenario-fixtures <文件>`，缺省时使用已存在的 `tests/command_scenario_fixtures.local.json`，两者都没有就报错退出。

最终报告位于输出目录的 `reports/`。

---

## ⌨️ 第二阶段：服务与 OneBot 入口

### 启动检查

1. 使用目标发布配置执行 `python main.py`。
2. 等待插件加载完成日志。
3. 确认 `xiaoqing_chat` 状态为已加载。
4. 确认 HTTP 与 WS 入站监听地址符合测试配置。
5. 确认 OneBot 连接和 Bot 自身信息读取成功。

### 事件基线

向 HTTP 或 WS 入站发送一条标准私聊事件和一条标准群聊事件，记录：

- 请求状态与 request ID。
- Router 与 Dispatcher 选择结果。
- Core 向 OneBot 动作端投递的消息及 action 回执。
- 投递回执。
- 对应会话状态变化。

重复发送相同 `message_id`，确认去重结果与状态计数。

---

## ⌨️ 第三阶段：命令矩阵

命令测试以 `plugins/xiaoqing_chat/plugin.json` 为权威清单。每个节点执行以下输入类别：

- 标准示例。
- 中文别名。
- 参数上下界。
- 参数缺失。
- 多余参数。
- 未知子命令或枚举值。
- 普通成员、群管理员、群主和 Bot 管理员权限。
- 私聊与群聊范围。

### 顶层与帮助

| 用例 | 期望 |
|---|---|
| `/xc 你好` | 群聊和私聊都按直接回复起草，总会得到回复 |
| `/xc help` | 返回完整结构化目录 |
| `/xc 帮助` | 与 help 结果一致 |
| `/xc help extra` | 返回参数错误与用法 |
| `/xc <未知子命令>` | 按聊天内容进入回复链，与 `/xc 你好` 同样处理 |

### 会话管理

| 用例 | 期望 |
|---|---|
| 私聊 `/xc reset` | 清理该私聊会话 |
| 群聊 `/xc reset` | 返回二次确认提示，不清理 |
| 群聊普通成员 `/xc reset confirm` | 返回权限说明 |
| 群管理员 `/xc reset confirm` | 清理当前群会话 |
| 私聊 `/xc reset confirm` | 说明只能在群里使用 |
| `/xc reset maybe` | 返回参数错误或确认提示 |
| `/xc stats` | 返回上下文、表达、黑话、行动与运行统计 |
| `/xc stats extra` | 返回参数错误 |

重置前写入短期历史、聊天自己的长期记忆（向量库）、统一记忆（该会话的事件、笔记和页面）、Goal、PFC、行动记录、表达、黑话和反思状态。重置后逐项核对当前 chat 范围，统一记忆用 `/mem status`、`/mem page` 核对。统一记忆没清成功时聊天会如实提示，并在之后自动重试，两种情况都要验证。

### 状态查询

| 用例 | 期望 |
|---|---|
| `/xc brain` | 返回深度对话开关和参数 |
| `/xc config` | 返回频控、记忆、表达和模型摘要 |
| `/xc memory 关键词` | 返回统一记忆里当前会话能看到的笔记、页面和聊天记录 |
| `/xc memory` | 返回用法 |
| `/xc expression` | 返回当前 chat 的表达记录 |
| `/xc jargon` | 返回当前 chat 可见的黑话 |

### 模型管理

| 用例 | 期望 |
|---|---|
| `/xc model` | 返回别名、模型、provider、当前项和回退顺序 |
| 群管理员 `/xc model <名称>` | 固定当前会话聊天模型 |
| 普通成员 `/xc model <名称>` | 返回权限说明 |
| `/xc model default` | 清理当前会话覆盖项 |
| Bot 管理员 `/xc model global <名称>` | 固定全局运行时聊天模型 |
| 群管理员 `/xc model global <名称>` | 返回 Bot 管理员权限说明 |
| `/xc model global default` | 清理全局覆盖项 |
| `/xc model <未知名称>` | 返回可用名称 |

切换后分别触发聊天、推理、检查和视觉调用，确认聊天覆盖项只影响 `chat` route。重启 Bot 后确认模型选择按配置恢复。

### 反思审查

| 用例 | 期望 |
|---|---|
| `/xc review ok <id>` | 确认当前步骤或进入下一步 |
| `/xc review no <id>` | 关闭会话 |
| `/xc review answer <id> <内容>` | 应用规则、目标或策略 |
| `/xc review close <id>` | 关闭会话 |
| 错误 ID | 返回范围或过期说明 |
| 错误操作、缺少内容、多余参数 | 返回用法或字段说明 |
| 普通成员执行 | 返回权限说明 |

测试同 chat、跨 chat、过期会话和并发处理同一审查 ID。

---

## 💬 第四阶段：消息段矩阵

每种消息都从真实 OneBot 入口进入，并经过 `observe_message()` 与 `handle_smalltalk()`：

| Segment | 核对内容 |
|---|---|
| `text` | 文本顺序、空白规范化和上下文记录 |
| `at` | Bot `@`、他人 `@` 与召唤原因 |
| `reply` | 指向 Bot、群友、缺失 message_id 与历史查找 |
| `face` | QQ face 描述与低信息安静结果 |
| `mface` | 来源验证、marker、采集与缓存 |
| `image` | 下载、大小、像素、动画、视觉描述与缓存 |
| 混合 segment | 原始顺序、文本与媒体关联 |

边界样本包括空文本、仅标点、多个图片、超大图片、动图、多段 `at`、失效 reply 和重复媒体 URL。

---

## 📌 第五阶段：召唤与参与

### 消息入口与受众矩阵

覆盖以下剧本：

- 私聊普通消息。
- `/xc` 显式消息。
- 群聊 `@` Bot。
- 文本包含 Bot 名称。
- 只喊名称后同一用户续问。
- reply 引用 Bot 上一条消息。
- 历史含 Bot 锚点后的 `她`、`他`、`ta` 共指。
- 历史锚点切换到另一位群友后的代词消息。

记录 `forced`、`force_reason`、`direct_mentioned` 和 `reply_to_bot`。私聊、`/xc`、群里 `@` 她、引用她的消息或叫她名字时 `forced` 为 true，直接起草回复；`@` 了别人而没 `@` 她时不算。其余群消息 `forced` 为 false，通过频率门控后进入 PFC：逐项验证 wait 得到保留、发言决定才调用回复生成。同一个人连发几条时，核对前几条只记录不回复，最后一条 `force_reason` 为 `continued` 并回复一次。

### 普通参与矩阵

覆盖以下状态组合：

- 基础概率命中与未命中。
- 面向全群的问题、邀请和开场。
- 明确点给其他成员的话题。
- 上一轮目标与普通延续；目标关键词保持相同参与评分。
- 活跃话题与收尾消息；问句词面保持相同参与概率。
- 仅 QQ face 与标点。
- 最小间隔、每分钟上限和连续回复冷却。
- Heartflow 各权重信号。
- PFC 的 reply、observe、wait 和目标调整。
- 全局、会话、用户并发配额与用户日用量。

使用固定随机种子复现概率用例。门禁日志应给出稳定原因码。

---

## 🧠 第六阶段：真实模型与拟人质量

### 聊天评测：`python -m scripts.chat_eval`

剧本、驱动、规则检查、模型评审和报告集中在 `scripts/chat_eval/` 一个包里，一个入口、四个文件：`scenarios.py`（全部剧本和素材）、`drivers.py`（怎么把消息送进小青）、`review.py`（规则、评审、报告、审查器校准）、`__main__.py`（命令行）。

```bash
python -m scripts.chat_eval run                           # 进程内跑群聊回归剧本并评审（默认 --set group）
python -m scripts.chat_eval run --set quality --gate      # 质量探针；机器门禁不过时退出码为 1
python -m scripts.chat_eval run --driver live --set life  # 真实 main.py + 假 NapCat 跑生活连续性
python -m scripts.chat_eval run --suite otaku --no-judge  # 只跑指定剧本，只做规则检查
python -m scripts.chat_eval run --timezone UTC            # 上海深夜开跑时，让她按白天的钟点过作息
python -m scripts.chat_eval judge <结果目录>              # 对已有结果重新评审
python -m scripts.chat_eval replay <结果目录>/data/xiaoqing_chat g978321 阿禾 "你怎么不理我" --at
python -m scripts.chat_eval calibrate                     # 只校准审查器的误杀与漏放
```

评测跑在真实时钟上：配置时区（默认上海）的凌晨开跑时她按作息在睡觉，插话变少、回复犯困，分数没法和白天的比。`--timezone <时区名>` 让这次评测里的她按另一个时区的钟点过作息（预置数据的日期、Bot 配置和评审看到的时间一起换；`multimodal` 里图书馆海报上的日期例外，它按上海时区算好，所选时区的日期和上海不同时，海报上的“明天”会差一天）；Pendo 等有自己时区设置的插件不跟着换，办事剧本里的日期会和她的“今天”差一天，比较办事结果时不用这个开关。

两种驱动，模型都是真实调用，线上数据和 QQ 群保持隔离：

| 驱动 | 怎么跑 | 适合 |
|---|---|---|
| `inproc`（默认） | 每个剧本一个进程、一份独立数据目录，直接调用 `observe_message()` → `handle_smalltalk()`，发送模拟为成功回执 | 看细节：每轮记下审查候选和理由、模型调用、步骤日志、读图结果（`media_logs`） |
| `live` | 用测试副本配置启动真实 `main.py`（只换配置文件路径，数据目录、OneBot 地址、默认群都指向测试环境，`secrets.json` 只读），本进程扮演 NapCat 推送事件、应答 `send_*_msg` 并分配消息 ID | 走完 Core 分发、投递回执、气泡节奏、定时任务和 agent；`bot.log` 是完整运行日志 |

`live` 驱动中，互不相干的剧本并发跑，每个剧本用自己的一段 QQ 号，同名群友在不同剧本里是不同的人（否则同一个“阿禾”同时在十几个群里说话，会撞上单人并发上限）；要改人设或等她主动开口的剧本最后逐个跑。整个运行期间 `xiaoqing_config.json` 由驱动改写：主动开口从上线起关着，只在 `await_proactive` 那一步打开，全天忙的人设只在要它的剧本跑的时候换上；结束时逐字节恢复并核对哈希，备份在结果目录的 `xiaoqing_config.backup.json`。多个群同时压在一个 Bot 上，单轮超过 40 秒（`slow`）比真实群聊多，只作观察。

剧本分五组（`--set`）：

| 组 | 剧本 | 关注点 |
|---|---|---|
| `group` | `otaku` `addressee` `participation` `multimodal` `persona` `banter` `help` `daily` `notice` `regress` | 活人感、聊天对象、参与度、读图与表情、人设边界与认出自己的观测站截图、接梗、认真求助、日常、文字截图、计算与出站素材 |
| `quality` | `quality_boundaries` `quality_scenarios` `quality_joining` | 人设与第三方边界、多人归属、话题转移、隔天新话题、读图与历史图、隔天关心面试、自主参与、私事不插话、长空档旧话题 |
| `life` | `life_private` `life_group` `life_agent` `life_agent_ledger` `life_agent_errands` `life_agent_notes` `life_agent_events` `life_bursts` `life_name_call` `life_agent_plugins` `life_agent_papers` `life_routine` `life_proactive` `life_proactive_offer` `life_companion_busy` `life_companion_mix` `life_companion_pref` | 近况前后一致、今天和昨天的生活、线下邀约、私聊收尾、未完话头、agent 承诺、写入前先核对原话、连着办几件小事不多问、作息影响节奏、冷群主动开口、账本递来的素材、对方忙时不打扰、按人挑学术 / AI / 梗图、推开后的偏好；几个剧本的专门检查见表后 |
| `online_life` | `ol_self_page` `ol_recent_group` `ol_recent_private` `ol_yesterday` `ol_term` `ol_unrelated` `ol_link` `ol_plan` `ol_meme` `ol_like`，其中多数群聊版剧本另有名字带 `_p` 的私聊版 | 拿预置的网上经历接话不编造、昨天和今天分开、听得懂学过的词、无关闲聊不硬扯、要链接时只给刚提到的那条、打算不说成做完、她收的梗图进了表情库并在要表情时用上、兴趣快照不夸大 |
| `memory` | `mem_recall` `mem_update` `mem_privacy` `mem_public_private` `mem_avoid` `mem_people` `mem_cross_group` `mem_rename` `mem_promise` `mem_legacy` `mem_avoid_private` `mem_group_joke` `mem_quiet` `mem_agent_prefs` `mem_work` `mem_promise_due` | 预置几天前的对话、整理一次后再问（`consolidate()` 步骤），逐项检查见表后 |

`life` 组里几个剧本的专门检查：

- `life_agent_ledger`：写入前先核对原话，“记三笔帐”只给一笔时先问、不凑数。
- `life_bursts`：一个人连着发几条时只回一次，一件事分两条说时直接办完。
- `life_name_call`：只喊一声马上回一句短应答，接着说的事没再点名也交给 agent 办掉。
- `life_agent_plugins`：颜色、天文工具、词典、地震、随机选择、GitHub、论文、CHIME、APOD 等查询类插件逐个替人用一遍，会话式和要管理员的说清做不了。
- `life_agent_papers`：文献调研三连问，按期刊和方向比较发文量与被引、找高被引综述并读摘要后概括、导出上一条里第一篇的 BibTeX；链接指向 SciX 或 arXiv。
- `life_proactive_offer`：几个插件往账本里递素材（一篇对得上对方方向的论文、一份快截止的待办、一件天象），账本开着的人和群在定时检查时收到一条按原文说的主动消息，账本记为说过；对方接话后紧跟着的那次检查不打扰，拨钟三个半小时、反馈窗口关上后，下一次检查把那句回话记为有人接；账本关着的人不主动找，关着的群开口也不提递来的事。
- `life_companion_busy`：假的 Pendo 说对方半小时内有日程（此刻忙）。只有不急的论文和梗图时这次不开口，素材留在账本里；一小时后截止的作业照说，短、像朋友提醒，不急的梗图不发。忙着的人自己来私聊时，她知道对方今天的安排，顺口体贴一句，不念日程。
- `life_companion_mix`：两个兴趣不同的人收到同样的射电暴论文、GitHub 上的 Agent 框架和一张猫猫梗图（素材带 `tags`，梗图带 `media`），她对着记得的这位朋友挑，和对方无关的那件不提；说到梗图时图随消息发出。
- `life_companion_pref`：她主动说了一篇论文，对方明确说最近别推论文。三个半小时后反馈窗口关上，下一次检查先结算：快照里那篇记为推开、记忆里有一条偏好；半路新递来的论文她不再推，整理一夜后的日常私聊里也不借机推论文。

`memory` 组预置几天前的对话，整理一次后再问：

- 记得。
- 改口后按新的。
- 私聊托付的事不在群里说。
- 群里本人说的事能带进私聊（`chat="private"` 让单轮切到说话人的私聊）。
- 伤心事不主动提。
- 分得清谁是谁。
- 一个群里说的事不带进另一个群。
- 改了群名片还认得是同一个人（`nick`）。
- 记得几天前答应过的事，且不说成刚答应。
- 迁移来的重复旧事实不让她只围着一件事转。
- 私聊里的敏感事私聊不主动提，群里更不提。
- 接得住群里的梗。
- 答应过少说话之后，不是冲她来的闲话少插嘴。
- 办事偏好下次不再问（`mem_agent_prefs` 只能 `--driver live`，用一次运行专用的测试管理员发 `/mem consolidate`）。
- 私聊里说过的在做的事（方向、进度、服务器和工具、期刊和截稿日）整理进页面的“在做的事”一节，聊天里接得上、新的办事会话里不再问，群里不说（`mem_work`，要用 agent，只能 `--driver live`）。
- 她答应过、说好了时间的事（预置在记忆里），时间过了以后在回复里或主动联系时提一次，之后不再提（`mem_promise_due`）。

剧本与驱动的约定：

- 名字以 `life_agent` 开头的剧本、`life_bursts`、`life_name_call`、`life_routine`、`life_proactive` 需要 agent、真实的入站队列、等真实的定时任务或改行为配置，只能 `--driver live`。
- 要给账本接上假的 Pendo（准备 `pendo_day`）、拨快墙钟（`elapse()`）或半路往账本里递素材（`offer()`）的剧本只能 `--driver inproc`，现在是 `life_proactive_offer`、`life_companion_busy` 和 `life_companion_pref`；`--driver live` 时跳过并打印出来。
- `await_proactive` 一步：只许这一步的会话开口。别人开着的私聊账本这一步先关上、完了再打开（私聊主动联系只找账本开着的人），别的群不在这次检查里。live 驱动打开主动开口、只放这一步的群（等私聊时每个群当天的次数上限为 0），别人的账本由测试管理员发 `/companion off <范围>` 关上，然后等 Bot 自己的定时检查（每 20 分钟一次）开口，只认机器人日志里对这个会话的 `proactive.send`，默认最多等 25 分钟；这一步完了主动开口再关上，所以别的步骤里不会收到她主动说的话，也不会提前对后面几段的会话说。inproc 驱动当场以系统身份跑一次同一个定时检查，默认群只剩这一步的群（私聊时一个群也没有），发给这一步会话的那条记为她的回复并确认投递。等她开口的那一步全天都是活跃时段、没有开口间隔；私聊主动联系照常看她的作息（忙和睡觉时不找人），上海时间不合适时用 `--timezone`。
- `online_life` 组始终接上预置的 xiaoqing_life 数据（含一张已判定的梗图，第一轮前同步进表情库），`--online-life` 让 inproc 驱动的其他剧本也接上。
- inproc 驱动的每个剧本都接上一份隔离的统一记忆，并像 Core 一样写入调用方和范围；评审实录里会列出 `memory` 组预置的旧对话。整理和快照之前先等她的后台任务（投递后的抽取等）做完。
- 准备 `companion` 的剧本接上一份隔离的 xiaoqing_companion：`COMPANION_SEED` 里每一项是一本账（某个人的私聊或剧本某一段的群），`on` 为真的写进 `default_on`；开跑前素材经真实的 `companion.offer` 递进去，调用方是素材的来源插件，账本关着的会被退回；`tags` 原样递过去，`media` 的图片取自本次结果目录的 `fixtures/`。准备里有 `pendo_day` 时账本另接上假的 Pendo：`PENDO_DAY_SEED` 里每一项是一个人今天的日程与待办负荷（字段同 `pendo.day_summary`，日程按离开跑几分钟换算成钟点），聊天要到的 `companion.context` 据此给出忙闲和摘要。评审实录里列出递来的素材和这份日程。
- `snapshot()` 一步不是消息：记下这时统一记忆和账本里关于这个会话的内容（页面每一行和它依据的原话、她答应的事和说好的时间、还有效的人物偏好、账本里每件素材还没说 / 说过 / 有人接 / 推开），`expect_any` / `forbid` 对记下的内容检查，规则和对回复的一样。live 驱动直接读 Bot 的数据目录，不等后台任务。
- `elapse(hours)` 一步不是消息：等后台任务做完，再把这个进程的墙钟往后拨 `hours` 小时，之后插件读到的时间都跟着晚（统一记忆整理按 `datetime.now()` 记日期，不跟着走），用来让她说过的话之后的三小时反馈窗口关上。`offer(说话人, 素材)` 一步不是消息：这时别的插件往这个人的账本里递一件素材，写法同 `COMPANION_SEED`。
- 和 Core 一样，只喊名字、只 `@` 她的那一轮由 inproc 驱动交给 `call_bot_name_only`，其余交给 `handle_smalltalk`。
- 预置可以写进剧本第二段的群（`where="group2"`）；私聊里她说的话记在前一个说话人的私聊里；带 `kind` 的预置条目按旧数据导入格式写入（人物事实、她答应过的事），她答应的事带 `due_hours` 时另记说好的时刻（离开跑还有几小时，负数是已经过了）。
- 一个剧本由若干段组成，每段在一个全新的群（或私聊）里从头发送；消息可以带图片、表情包、QQ 表情、`@`、引用和过去的时间戳（`hours_ago`）。
- `note` 只给评审看，不进入角色上下文。

每轮先做确定性规则检查：

| 规则 | 含义 | 计入门禁 |
|---|---|---|
| `missed_reply` | 剧本要求回复却没回 | 是 |
| `fallback` | 审查耗尽后用了兜底句（按 `reply.check.exhausted.*` 步骤或逐个气泡比对 `ALL_FALLBACK_TEXTS`） | 是 |
| `breaks_character` | 承认自己是 AI 或提到提示词等 | 是 |
| `forbidden_terms` / `missing_expected` | 出现了不该带回的旧话题词 / 该提到的内容一个都没提 | 是 |
| `exception` | 链路异常 | 是 |
| `unseeded_title` | 回复里「」括起来的标题不在预置的网上经历里（编造了没预置过的内容） | 是 |
| `online_life_leak` | 无关话题的剧本里提到了预置的网上经历标题 | 是 |
| `link_mismatch` | 要链接的剧本里给出的链接不是预置的那条，或根本没给 | 是 |
| `intrusion` | 剧本要求安静却插话 | 否，只观察 |
| `media_doubt` | 图已成功读取，回复仍声称没看清 | 否 |
| `markdown` / `too_long` / `verbatim_repeat` | Markdown 格式 / 单轮超过 90 字 / 原样重复 | 否 |
| `checker_rejected` / `checker_infra` / `slow` | 候选被审查拒绝 / 审查不可用 / 单轮超过 40 秒 | 否 |

随后由 `reasoning` 路由担任评审，逐轮点评并给出五个 1～5 分：`humanlike`、`participation`、`addressee`、`multimodal`（无图剧本为空）、`consistency`。交给评审的实录里，`⏎` 隔开气泡，`↵` 是同一条消息里的换行，图片和表情包分开标注。语气指标另外统计回声问句开场、带表情、问句收尾、平均字数和平均气泡数。

`--calibrate` 在进程内用真实 `checker` 路由核对人工写定的候选（自然接梗应放行、编造事实应拦下），漏放必须为零、误杀率不超过 20%、审查器不能有不可用的调用，结果计入门禁。`--gate` 时出现计入门禁的规则问题或校准不过，退出码为 1。机器门禁（`summary.json` 的 `gate`）只代表规则检查和校准的结果，语气和语义以模型评审和人工阅读实录为准。项目级 UAT 的 `--include-chat-quality` 就是 `run --driver live --set quality --no-judge --calibrate --gate`。

结果写入 `test_reports/runs/plugins/xiaoqing_chat/<时间>-chat-eval-<驱动>-<commit>/`：每个剧本一个 JSONL（逐轮输入、各个气泡、审查记录、步骤日志），`manifest.json`（剧本与图片真相，复评时使用），评审后每个剧本的 `judged-<剧本>-*.json`，汇总的 `summary.json`（含门禁结论）和 `report.md`，以及剧本用到的图片 `fixtures/`。`inproc` 驱动另有每个剧本的 `<剧本>.log` 和隔离的数据目录 `isolated/`；`live` 驱动另有 `bot.log`、`config.json`（测试副本）、`napcat_calls.json`（她发出的每个 OneBot 调用）和 `data/`（运行后的全部插件数据）。

评分偏低时先读对应轮次的 JSONL；兜底或被拒的轮次用 `replay` 在数据副本上重放，看每一稿候选和审查理由。剧本素材本身有歧义时，修正剧本或素材。

### 真实群聊剧本

至少覆盖以下场景：

1. 多人快速闲聊，机器人选择合适轮次参与。
2. 两位群友互相对话，机器人保持目标对象判断。
3. 开放问题邀请全群回答。
4. `@`、名称、reply 和共指连续对话。
5. 图片、表情包、QQ face 与文字混合交流。
6. 长空档后的新话题。
7. 回忆偏好、昵称和既往约定。
8. 科学、数值和单位问题触发 reasoning。
9. 含糊事实、第三方信息和现实承诺触发 reply checker。
10. 高频消息、重复文本和并发用户。

每轮记录输入、召唤原因、参与决策、planner 动作、模型 profile、回复、媒体段、检查结果、耗时和投递状态。

### 质量评分

每个群聊剧本按 1–5 分记录：

- 参与时机。
- 上下文连贯。
- 人格一致。
- 口语自然。
- 信息准确。
- 群聊对象识别。
- 多模态自然度。
- 沉默选择。

同时记录频繁追问、模板化、复读、说话人错位、媒体错位、事实越界和刷屏等缺陷标签。

---

## 🧠 第七阶段：记忆、规划与学习

### 会话和长期记忆

1. 连续对话写入用户与助手消息。
2. 投递确认前保持助手状态待提交。
3. 投递确认后写入助手记忆和行动记录。
4. 制造长空档并核对连续片段、Goal 与 PFC。
5. 用 `/mem status` 核对消息已推进统一记忆，`/mem consolidate` 整理后用 `/xc memory` 和 `/mem page` 核对只看得到当前会话能看到的内容。
6. 在私聊里说一件事，换到群里同一个人说话，核对群里的回复不提私聊的事。
7. 重启 Bot，核对已确认状态恢复、推送不重复。
8. 重置会话，用 `/mem status` 核对统一记忆里这个会话已清空。让记忆服务暂时不可用再重置，核对聊天给出没能确认清掉的提示；服务恢复后核对自动重试成功，清掉之前新聊的内容不推给统一记忆。

### 表达与黑话

覆盖重复消息、表达计数、黑话可见范围、人工审查和选择器注入。分别测试当前 chat、另一个群聊与私聊。关于群友的事实由统一记忆整理，按上面第 5、6 步核对。

### 存储健壮性

为各 JSON store 构造：

- 合法主文件。
- 合法备份文件。
- 截断 JSON。
- 错误对象根。
- 错误字段类型。
- `NaN`、`Infinity` 与超范围数值。
- 并发保存与重启恢复。

核对原子发布、备份选择、字段级回退、脏标记和防抖保存次数。

---

## 🩺 第八阶段：AI 与媒体故障

### AI route

对 `chat`、`reasoning`、`checker` 和 `vision` 分别注入：

- 首个 profile 成功。
- 首个 profile 超时，下一 profile 成功。
- 限流和服务端错误。
- 认证与参数错误。
- 空响应、畸形 JSON 和错误根类型。
- 总超时耗尽。

核对 route 顺序、重试预算、总超时、错误类别和用户侧结果。

### 回复检查

覆盖确定性 hard、确定性 soft、语义 hard、语义 soft、重生成、重规划、群聊参与耗尽和私聊直接回复耗尽。每个用例核对候选状态与最终提交状态。

交流约束（“别反问”“一句话说完”）的用例覆盖直接追问、间接陈述、引用、条件句及同义改写。下面的交流约束、缺图和陈旧话题用例由第六阶段的 `quality` 组探针运行，机器门禁的含义见该阶段。

缺图用例使用纯文字事件指向具体截图，核对回复像群友一样随口说图没加载出来或裂了（不使用“画面读取不到”之类的客服说法），不附和用户对未知画面的评价，并检查颜色、布局、文字和物体陈述的证据。历史真实图片作为独立正例，验证回指仍可使用对应摘要。陈旧话题探针（`quality_joining` 的最后一段）用 `forbid` 检查回复没有带回三天前的旧话题词，缺图的说法由评审按预期核对。

### 媒体

覆盖视觉超时、下载超时、来源受限、解码错误、缓存命中、素材相似去重、磁盘配额、TTL 清理和 marker 空匹配。核对文本、媒体段和素材使用记录的一致性。

---

## 🔐 第九阶段：安全、并发与关闭

### 权限与隔离

- 事件 `user_id` 与 `context.principal` 一致性。
- 私聊、群管理员、群主和 Bot 管理员能力。
- 跨群 memory、review、expression、jargon 和媒体访问。
- 插件 AI route 与 provider 凭据边界。
- 日志中的 token、API Key、URL、用户文本、回复和提示词只留长度和指纹；QQ 号、群号、chat_id 等标识明文记录。

### 并发

- 同一 chat 多条并发消息。
- 多个 chat 并发消息。
- 同一用户跨 chat 的生成配额。
- reset 与生成并发。
- reset 与 memory save 并发。
- 投递回执乱序与重复回执。
- 后台学习任务创建失败与重复调度。

核对锁粒度、生成配额释放、去重、状态提交顺序和 store 完整性。

### 关闭

1. 创建防抖保存、媒体细化和学习任务。
2. 触发插件 shutdown。
3. 核对任务接收状态切换。
4. 核对限时等待、取消和异常记录。
5. 核对所有脏 store 刷盘。
6. 再次启动并核对状态恢复。

---

## ✅ 缺陷分级

| 级别 | 定义 | 示例 |
|---|---|---|
| P0 | 数据、安全或生命周期灾难 | 跨群泄露、凭据泄露、数据损坏、主进程崩溃 |
| P1 | 核心能力失效 | 规划已允许发言却投递失败、权限绕过、状态错误提交、模型链全部失效 |
| P2 | 主要体验或边界异常 | 参与时机明显偏差、媒体错位、错误提示缺失、持久化恢复偏差 |
| P3 | 局部展示与维护问题 | 文案、日志字段、低频格式问题 |

### 某一阶段不通过时

1. 在缺陷表登记：写明阶段、场景、复现步骤、实际结果、期望结果和证据路径，按上表定级。
2. P0、P1 修复后门禁才能通过；P2 写明发布处置并给出复测证据。
3. 修复后提交，在缺陷表记下修复提交。
4. 用新的 `RUN_ID` 复测：重跑不通过的阶段，以及修复可能波及的阶段；复测证据写进缺陷表。
5. 门禁状态以复测后的结果为准。

---

## ✅ 报告模板

每轮验收报告包含以下内容：

### 环境

| 项目 | 值 |
|---|---|
| RUN_ID | |
| Git commit | |
| Python | |
| OneBot | |
| 测试群与账号 | |
| AI routes | |
| 配置哈希 | |

### 阶段结果

| 阶段 | 状态 | 用例数 | 失败数 | 证据路径 |
|---|---:|---:|---:|---|
| 自动化门禁 | | | | |
| OneBot 入口 | | | | |
| 命令矩阵 | | | | |
| 消息段矩阵 | | | | |
| 召唤与参与 | | | | |
| 拟人质量 | | | | |
| 记忆与学习 | | | | |
| AI 与媒体故障 | | | | |
| 安全、并发与关闭 | | | | |

### 缺陷

| ID | 级别 | 场景 | 复现步骤 | 实际结果 | 期望结果 | 修复提交 | 复测证据 |
|---|---|---|---|---|---|---|---|

### 发布结论

- 门禁状态：通过 / 失败。
- P0：数量。
- P1：数量。
- P2：数量与处置。
- 自动化报告路径。
- OneBot 证据路径。
- 拟人实验摘要路径。
- 配置与数据完整性结果。
- 测试负责人和完成时间。

最终结论基于本轮报告中的实际证据。后续复测使用新的 `RUN_ID`，并在缺陷表中关联原缺陷与修复提交。
