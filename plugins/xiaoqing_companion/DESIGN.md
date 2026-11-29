# XiaoQing Companion 完整设计文档

本文档定义 `xiaoqing_companion` 从“单向素材收件箱”演进为**跨插件主动陪伴中枢**的完整架构、数据契约与分阶段实施规格，面向开发者与编码 Agent（如 Codex）直接照此实现与验收。

---

## 1. 产品目标与核心体验

让小青做到接近 Dots / Muse / Grok Bot 的个人主动陪伴体验：

1. **把分散的插件联合起来**：覆盖用户的四大关注面，彼此共享状态而不是各自盲目推送：
   - **日程与待办**：`pendo`（今日日程负荷、即将到来的事件、待办与逾期压力、每日简报与提醒）、`xiaoqing_agent`（定时任务、后台任务与待批准项）；
   - **学术与研究**：`arxiv_filter`（论文筛选与相关/不相关反馈）、`ads_paper`（新引用、研究兴趣新论文、截稿日期）、`apod`（每日天文图）；
   - **AI 与技术动态**：`codex`（arXiv / AI 每日摘要）、`github`（GitHub Trending 中与用户兴趣匹配的 AI / 开源项目）、`xiaoqing_life`（上网看到的新知与技术动态）；
   - **有意思的、梗图与 Meme**：`xiaoqing_life`（网上生活经历、热梗、已导入的表情包与梗图库）、`twitter`（缓存的趣图与 meme）、`xiaoqing_chat`（主动发言时可自然附带配图或表情包）。
2. **有分寸的主动发言**：不是机械定时播报，而是结合用户**此刻忙不忙**（日程负荷）、**通常几点在**（聊天节律）、**最近聊了什么**（记忆与对话历史），在合适时机自然开口，支持纯文字或图文/梗图。
3. **越用越懂我**：
   - **短期自适应**：按近 30 天滑动窗口统计 `(source, kind)` 与主题标签 `tags` 的接话/推开反馈，自动衰减旧偏好；
   - **长期语义记忆**：把对话与反馈中明确暴露的兴趣、雷区、打扰时机偏好沉淀进 `xiaoqing_memory`（`person.pref`），同时在**主动开口**与**日常私聊回复**中都生效。

---

## 2. 架构边界与硬红线（必读）

### 2.1 分层职责

```mermaid
flowchart LR
    subgraph Sources["各领域插件（Push 事件 / Pull 状态）"]
        Pendo["pendo\n日程/待办/简报"]
        Arxiv["arxiv_filter & ads_paper\n论文/引用/截稿/反馈"]
        AI["codex & github\nAI摘要/Trending"]
        Fun["xiaoqing_life & twitter & apod\n趣事/梗图/配图"]
        Agent["xiaoqing_agent\n定时任务/待审批"]
    end

    subgraph Hub["xiaoqing_companion（纯数据与聚合中枢）"]
        Ledger["账本 Ledger\ninbox / claims(120s) / spoken(30d)"]
        Snapshot["状态聚合 companion.context\n并发拉取只读摘要 + 30d互动倾向"]
    end

    subgraph Brain["xiaoqing_chat（思考、起草与发送）"]
        Proactive["主动发言\nproactive / proactive_private"]
        Passive["日常私聊回复\nreply_plan"]
        React["3h 反应评估\n_reactions"]
    end

    Memory["xiaoqing_memory\n人物页 / person.pref / person.loop"]

    Sources -- "Push: companion.offer\n(title/detail/tags/media/due_at)" --> Ledger
    Snapshot -- "Pull: pendo.day_summary\narxiv.feedback / agent.overview" --> Sources
    Ledger -- "companion.material / claim" --> Proactive
    Snapshot -- "companion.context" --> Proactive
    Snapshot -- "companion.context" --> Passive
    Proactive -- "report_outcome" --> Ledger
    React -- "engaged / declined" --> Ledger
    React -- "明确偏好 note -> person.pref" --> Memory
    Memory -- "memory.recall" --> Proactive
    Memory -- "memory.recall" --> Passive
```

| 模块 | 职责 | 明确不做的事 |
|---|---|---|
| `xiaoqing_companion` | 存每个 `u<QQ>` / `g<群>` 的软素材账本、近 30 天滑动排序、聚合各插件只读状态快照（`companion.context`）、`/companion` 管理命令 | **不调 LLM、不发消息、不读聊天记录、不另建用户画像库** |
| `xiaoqing_chat` | 结合记忆页 + 状态快照 + 账本素材 + 网上生活经历决定是否开口、起草图文消息、发后 3 小时评估用户反应并把明确偏好写回记忆 | 不直接直连各业务插件数据库 |
| `xiaoqing_memory` | 长期记忆唯一真相源（人物页、兴趣、雷区 `person.pref`、未完话头 `person.loop`） | 不负责素材排队与推送节流 |
| 各领域插件 | 发现值得说的事调用 `offer_material`（Push）；有实时状态值得感知的提供只读摘要服务（Pull） | 不各自维护一套主动聊天逻辑或与聊天抢发送权 |

### 2.2 绝对红线（Non-Goals，防止过度设计与不收敛）

> 历史教训：此前引入跨插件发送权移交（`handoff`）、永久租约、30 天墓碑表与三态结算导致系统退化为分布式两阶段提交（2PC），迭代多轮无法收敛。实施本文档时**严格遵守以下红线**：

1. **契约一律为 Best-Effort（尽力而为）**：主动陪伴是软体验，不允许增加任何跨插件强一致交接、发送权回退兜底、永久租约（`until=None`）、墓碑拦截表（`closed`）或阻塞 Core 结算的重试异常。
2. **所有认领统一短租约**：`claim` 统一 120 秒过期自动回退收件箱；`retract` 只删除未认领项；账本关闭时拒收绝不写盘。
3. **零冗余持久化**：`outcomes` 与 `tag_outcomes` 全部由近 30 天 `spoken` 明细实时聚合，不在磁盘另存永不衰减的计数器。
4. **任何外部插件不可用都必须优雅降级**：`companion.context` 并发拉取各插件摘要时，单个插件未安装、关闭、超时（单次上限 2 秒）或返回错误时直接跳过该段，不影响其余段与主流程。

---

## 3. 核心契约设计

### 3.1 递素材：`companion.offer`（Push 通道升级）

在现有必填字段（`scope`、`kind`、`title`、`dedupe_key`）与可选字段（`detail`、`source_ref`、`importance`、`due_at`、`expires_at`）基础上，新增两个**完全向后兼容的可选字段**：

| 字段 | 类型 | 约束 | 用途 |
|---|---|---|---|
| `tags` | `list[str]` | 可选，至多 5 个，每个非空且至多 24 字，自动小写去重 | 主题标签（如 `["ai", "agent"]`、`["meme"]`、`["astronomy", "frb"]`），用于细粒度兴趣匹配与 30 天标签权重 |
| `media` | `dict \| None` | 可选，格式 `{"path": str, "caption": str}`；`path` 长度 ≤ 500，`caption` 可选 ≤ 200 | 附带的本地图片路径（梗图、APOD 天文图、Twitter 趣图），聊天发送该素材时可一并附带图片段 |

**存储与去重规则**：
- `spoken` 保留近 30 天，记录字段增加 `tags`（不存 `media` 路径，避免过期图片引用堆积）。
- 24 小时来源上限 `max_offers_per_source_per_day` 同时计入最近 24 小时 `inbox` 未说与 `spoken` 已说条数。

### 3.2 排序公式（含标签级细粒度自适应）

排序仍保持简单可核对：
1. 到期时间 `due_at` 在 2 小时内的（含已过未过期）按 `due_at` 先后排最前；
2. 其余素材按 `score = importance × kind_rate × tag_factor` 从高到低，同分按 `offered_at` 先后：
   - `kind_rate = (kind_engaged + 1) / (kind_spoken + kind_declined + 2)`（基于近 30 天 `(source, kind)` 统计，无记录时为 0.5）；
   - `tag_factor`：若素材带 `tags`，对每个在近 30 天内出现过的 tag 计算 `rate_t = (tag_engaged + 1) / (tag_spoken + tag_declined + 2)`，取均值后乘以 2（使无历史的中性值为 1.0，范围约 `[0.2, 2.0]`）；无 `tags` 或无历史时 `tag_factor = 1.0`。

这样即便同一个来源（如 `arxiv_filter` 的 `paper` 或 `github` 的 `trending`），用户喜欢 `llm` 但推开 `crypto` 时，也能在标签粒度自然分化。

### 3.3 状态快照：`companion.context`（Pull 通道升级）

由 `xiaoqing_companion` 提供，开放给 `xiaoqing_chat`（支持**主动私聊**和**日常私聊回复**两处调用）：

- **输入**：`{"scope": "u<QQ号>" | "g<群号>"}`
- **输出**：
  ```json
  {
    "enabled": true,
    "busy_now": false,
    "summary": "今天有 3 项日程（接下来：14:00 组会、16:30 讨论）；未完成待办 4 项，其中逾期 1 项\n近期论文反馈：相关 12 篇，不相关 3 篇\n近期主动话题反馈：arxiv_filter·paper（接话 4/5）；pendo·briefing（推开 2/3）",
    "schedule": { "...": "来自 pendo.day_summary，缺失时为 null" },
    "paper_feedback": { "relevant": 12, "irrelevant": 3 },
    "agent": { "schedules": 2, "approvals": 1 },
    "engagement": { "source": { "kind": { "spoken": 0, "engaged": 0, "declined": 0 } } }
  }
  ```
- **字段 `busy_now`（防打扰核心信号）**：
  - 由 `pendo.day_summary` 新增返回 `busy_now: bool` 与 `next_event_in_minutes: int | None`；
  - 当用户当前有正在进行中的日程，或下一场日程将在 30 分钟内开始时，`busy_now = true`；
  - `xiaoqing_chat` 主动私聊（`proactive_private.py`）读到 `busy_now == True` 时，**按 `held = "private_busy"` 处理**：只放行临近到期的紧急素材（`near_due`），推迟所有非紧急闲聊、梗图与论文推送，等日程结束后再自然开口。
- **日常私聊回复复用（`reply_plan.py`）**：
  - 当用户在私聊主动发消息给小青且账本开着时，轻量拉取一次 `companion.context`（超时 0.8 秒，失败忽略、绝不拖慢正常回复）；
  - 只注入不超过 3 行的 `summary`（主要是今日日程与待办负荷），让小青在日常聊天里也能自然知道“你今天日程挺满的”或“下午还有组会”。

### 3.4 轻量高优事件唤醒（解决“纯轮询缺乏即时感”）

不引入消息队列或复杂异步框架，复用现有 `chat.ledger_switched` 同类的单向轻量通知机制：

- 新增可选服务 `chat.urgent_offer`（`xiaoqing_chat` 提供，仅允许 `xiaoqing_companion` 调用）。
- 触发条件：在 `companion.offer` 成功收下一条素材后，若满足 `importance >= 0.9` 或 `due_at` 在当前时刻起 30 分钟内，异步 fire-and-forget 通知 `chat.urgent_offer({"scope": scope, "offer_id": id})`。
- `xiaoqing_chat` 侧收到通知后：
  - 按 `scope` 做 **5 分钟内存防抖**（5 分钟内已触发过或正在起草则直接忽略）；
  - 异步调度一次该单会话的主动检查（走完全相同的 `consider_private` / 群主动流程与预算、安静、防复读检查）；
  - 通知失败或超时静默记 INFO，完全依赖原有定时轮询兜底。

---

## 4. 四象限插件联合规划

### 4.1 日程与任务（已部分完成，补齐细节）

| 插件 | 接入方式 | 现状与改动 |
|---|---|---|
| `pendo` | Push (`companion.offer`) + Pull (`pendo.day_summary`) | 已有简报二选一与日程提醒 Push；已有 `pendo.day_summary`。**需补充**：在 `summarize_day` 中计算 `busy_now`（当前有进行中日程或 30 分钟内有日程）与 `next_event_in_minutes`，同时支持 `tags: ["schedule"]` / `["briefing"]`。 |
| `xiaoqing_agent` | Pull (`agent.overview`) | 已有 `agent.overview` 给 `/companion status`。**需补充**：允许 `companion.context` 在私聊下按范围汇总待批准项数量与最近定时任务数（或新增只读按范围摘要），让小青在合适时候顺口提一句“有件待你点头的任务”。 |

### 4.2 学术与研究（已接入主体，补齐反馈与配图）

| 插件 | 接入方式 | 现状与改动 |
|---|---|---|
| `arxiv_filter` | Push (`companion.offer`) + Pull (`arxiv.feedback`) | 已有论文 Push 与 `arxiv.feedback`。**需补充**：递交论文时带上 `tags`（论文领域/命中的关键词，至多 5 个）；`arxiv.feedback` 接入 `companion.context`（允许按 `scope` 查只读统计）。 |
| `ads_paper` | Push (`companion.offer`, `companion.retract`) | 已有新引用、研究兴趣新论文、截稿日期 Push 与撤回。**需补充**：递交时附带 `tags`（如 `["citation"]`、`["deadline"]` 及关键词），截稿日期临近时设为高 `importance`（0.9）。 |
| `apod` | Push (`companion.offer`) | **新增**：每日抓取 NASA APOD 成功后，向开启账本且配置/订阅了 APOD 的范围递交一条带 `media`（本地缓存天文图）与 `tags: ["astronomy", "apod"]` 的素材，让小青偶尔随手分享一张好看的星空图。 |

### 4.3 AI 与技术动态

| 插件 | 接入方式 | 现状与改动 |
|---|---|---|
| `codex` | Push (`companion.offer`) | 已有 arXiv 每日摘要 Push。**需补充**：带上 `tags: ["ai", "arxiv"]`。 |
| `github` | Push (`companion.offer`) | **新增**：增加每日一次轻量定时任务（或复用到现有抓取逻辑），抓取 GitHub Trending（`daily`）后，按关键词/语言（默认侧重 AI、LLM、Agent、Python 等，可配置）挑出至多 2 个高热项目，以 `kind: "trending"`、`tags: ["github", "ai", ...]` 递交到已开启的账本；由 `companion` 的近 30 天标签权重和 `xiaoqing_chat` 结合用户记忆决定值不值得聊。 |

### 4.4 有意思的、梗图与 Meme

| 插件 | 接入方式 | 现状与改动 |
|---|---|---|
| `xiaoqing_life` | 已有 `life.turn_context` (`share_candidates`) + `life.export_memes` | 已经直接接入 `xiaoqing_chat`。**需补充**：在 `proactive_private.py` 中，不再只用严格子串匹配 `matches_interests` 过滤所有分享候选——当有高共鸣的轻松趣事或新学到的梗时，在用户不忙（`not busy_now`）且很久没聊轻松话题时允许作为候选之一进入起草。 |
| `twitter` | Push (`companion.offer`) | **新增**：抓取到新图片缓存后（或在定时任务中），对开启了账本的用户偶发递交 1 条带 `media`（本地缓存图路径）、`kind: "meme_pic"`、`tags: ["meme", "fun"]`、`importance: 0.4` 的素材（低权重，绝不抢日程/论文风头，只在轻松空闲时段被选中）。 |
| `xiaoqing_chat` 主动图文发送 | 发送能力升级 | **新增**：`Outgoing` 增加可选字段 `image_path: str = ""`；① 若草稿引用的账本素材带有有效本地 `media.path`，发送时用文字 + 图片段一起发出；② 若草稿决定发轻松/玩梗内容且素材无图，可选由草稿 JSON 给出 `"meme_mood": "吐槽/开心/无语..."` 从本地 `emoji_library`（含 `xiaoqing_life` 导入的梗图）挑一张匹配的表情包一并发出。 |

---

## 5. “越用越懂我”双层进化机制

1. **反馈采集（不增加额外 LLM 轮次）**：
   - 保留现有 3 小时窗口结束后的 `_reactions`（checker LLM 一次调用同时产出每件素材的 `engaged / declined / unrelated` 和可选的长期偏好线索 `note`）。
   - `engaged / declined` 回报给 `xiaoqing_companion`：同时更新近 30 天 `(source, kind)` 与该素材 `tags` 的滑动接话率。
   - `note`（仅明确偏好/排斥/时机习惯时非空）通过 `memory_client.push_lasting` 写入 `xiaoqing_memory` 的 `person.pref`（已有去重逻辑）。
2. **反馈消费（让“懂我”真正影响行为）**：
   - **排序层**：近 30 天 `(source, kind)` × `tags` 权重自动把用户爱聊的主题顶上来、把推开的沉下去，且 30 天后自然衰减。
   - **起草层**：`xiaoqing_chat` 每次起草（主动私聊 + 日常私聊）都能看到 `memory` 人物页（含 `person.pref`）+ `companion.context`（含今日日程负荷 + 近 30 天互动倾向），从而自然调整选材、频率与语气。

---

## 6. 给 Codex 的分阶段实施清单

> **执行规则**：严格按 Phase 1 → Phase 4 顺序推进。每个 Phase 完成后必须跑完对应的 `pytest` 与 `ruff check`，全部通过后再进入下一 Phase；每个 Phase 独立可提交、可回滚。

### Phase 1：账本标签与媒体支持 + 日程忙碌感知（核心底座）
- **改动文件**：
  - `plugins/xiaoqing_companion/ledger.py`：
    - `_offer_record` 支持可选 `tags`（最多 5 个，每项 ≤ 24 字，小写去重）和 `media`（`{"path": str, "caption": str}` 校验）；
    - `spoken` 记录保存 `tags`；
    - 新增 `summarize_tag_outcomes(spoken)`，`_weight` 升级为 `importance * kind_rate * tag_factor`；
    - `read()` / `view()` 返回 `tag_outcomes` 或在 `outcomes` 旁提供标签统计。
  - `plugins/pendo/commands/scheduled.py`：
    - `summarize_day` 增加 `busy_now`（当前正在日程中或 30 分钟内有下一场日程）与 `next_event_in_minutes`。
  - `plugins/xiaoqing_companion/main.py`：
    - `context_snapshot` 透出 `busy_now`，并在 `summary` 中标明忙碌状态（如“接下来 15 分钟内有日程，此刻可能较忙”）。
  - `plugins/xiaoqing_chat/life/proactive_private.py`：
    - 拉取 `companion.context` 拿到 `busy_now`；当 `busy_now` 为真时按 `held = "private_busy"` 只放行临近到期的紧急素材。
- **验收标准**：
  - 新增单元测试覆盖 `tags` 校验与标签级排序分化、`media` 校验与透传、`busy_now` 计算与忙碌时拦下非紧急私聊主动消息。
  - 运行：`conda run -n normal python -m pytest tests/plugins/xiaoqing_companion tests/plugins/pendo/test_pendo_scheduled_runtime.py tests/plugins/xiaoqing_chat/test_xiaoqing_chat_proactive_life.py tests/plugins/xiaoqing_chat/test_xiaoqing_chat_proactive_material.py -q`

### Phase 2：日常私聊接入状态快照 + 主动图文/梗图发送
- **改动文件**：
  - `plugins/xiaoqing_chat/reply_plan.py`：
    - 在私聊回复构建上下文时，以 0.8 秒超时轻量调用 `companion.context`，若非空将 `summary` 注入系统上下文（失败或超时静默忽略，不阻塞回复）。
  - `plugins/xiaoqing_chat/life/proactive.py`、`plugins/xiaoqing_chat/life/proactive_private.py`：
    - `Outgoing` 增加 `image_path: str = ""`；
    - 当草稿引用的素材带有效本地 `media.path`（且文件存在）时，发送段附带图片段；
    - 草稿 JSON 支持可选 `"meme_mood"`，当无素材配图且草稿指定情绪标签时，从 `emoji_library` 选取一张匹配的梗图/表情包随消息一并发送；
    - `offer_block` 在素材有 `media.caption` 时附注一句“（附带图片：...）”，让模型知道这张图的内容。
- **验收标准**：
  - 测试覆盖：日常私聊注入 `companion.context` 及超时降级；主动私聊带 `media` 图片发送；主动私聊通过 `meme_mood` 附带表情包发送。
  - 运行：`conda run -n normal python -m pytest tests/plugins/xiaoqing_chat/ -k "proactive or reply_plan" -q`

### Phase 3：补齐四象限插件接入（学术 / AI / 趣图）
- **改动文件**：
  - `plugins/arxiv_filter/main.py`、`plugins/ads_paper/main.py`、`plugins/codex/manager.py`、`plugins/pendo/commands/scheduled.py`：
    - 递交 `offer_material` 时补齐语义清晰的 `tags`（学术关键词、`"ai"`、`"deadline"`、`"schedule"` 等）。
  - `plugins/github/plugin.json`、`plugins/github/main.py`：
    - 声明 `uses_services: ["companion.offer"]`，新增每日轻量定时任务抓取 Trending 并向配置或已开启的目标范围递交至多 2 条带 `tags` 的高热项目（默认关闭或仅在开启账本时生效，不主动刷群）。
  - `plugins/apod/plugin.json`、`plugins/apod/main.py` 与 `plugins/twitter/plugin.json`、`plugins/twitter/main.py`：
    - 声明 `uses_services: ["companion.offer"]`，在有新缓存图片时按低频（每日至多 1 条）递交带 `media` 与 `tags` 的素材。
- **验收标准**：
  - 每个新接入插件都有对应单测验证 `offer_material` 载荷合法（含 `tags` / `media`）且在 `xiaoqing_companion` 不在时零报错正常运行。
  - 运行对应插件测试与 `ruff check`。

### Phase 4：轻量高优事件即时唤醒 + 真实对话评测
- **改动文件**：
  - `core/models.py`、`core/interfaces.py`、`core/capabilities.py`、`core/app_plugin_context.py`：
    - 注册单向轻量通知服务 `chat.urgent_offer`（`xiaoqing_chat` 提供，仅 `xiaoqing_companion` 可调用）。
  - `plugins/xiaoqing_companion/plugin.json`、`plugins/xiaoqing_companion/main.py`：
    - `offer` 成功收下 `importance >= 0.9` 或 `due_at` 在 30 分钟内的素材时，异步 fire-and-forget 通知 `chat.urgent_offer`。
  - `plugins/xiaoqing_chat/plugin.json`、`plugins/xiaoqing_chat/main.py`、`plugins/xiaoqing_chat/life/proactive.py`：
    - 实现 `urgent_offer` 回调：按 `scope` 做 5 分钟内存防抖后异步调度该会话的主动检查。
  - `scripts/chat_eval/scenarios.py`：
    - 增加 2–3 个端到端评测剧本（忙碌日程防打扰、学术/AI/梗图混合选材、推开后偏好写回记忆并在下一轮生效），用真实模型验证口吻自然度（像朋友，不像播报机器）。
- **验收标准**：
  - 单元测试验证高优素材触发即时唤醒、5 分钟防抖生效、聊天不在时 `offer` 照常成功。
  - 运行全量 companion / core / pendo / chat proactive 测试套件与 `ruff check` 全部通过。
