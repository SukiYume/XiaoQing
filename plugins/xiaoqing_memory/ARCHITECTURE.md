# XiaoQing Memory 架构

本文面向维护者，说明模块划分、读写数据流、和三个调用方之间的桥。功能和配置见 [README.md](README.md)，设计取舍见 [DESIGN.md](DESIGN.md)。

## 数据流

```text
                 每轮取用（纯内存，不调模型）
  chat ──recall──►┌──────────────────────────────────────────┐
  agent ─recall──►│ 常驻块：按预算从页面和笔记里取几行          │
                  ├──────────────────────────────────────────┤
                  │ 页面：人物页 / 群页 / 自我页               │◄─┐
                  ├──────────────────────────────────────────┤  │ 夜间整理
                  │ 笔记：带范围、来源、摘录的原子记录          │◄─┤（写笔记、并页面、
                  ├──────────────────────────────────────────┤  │  核对、清理）
  chat ──record──►│ 事件：只追加的原始记录                     │──┘
  agent ─record──►│                                          │
  life ──record──►└──────────────────────────────────────────┘
```

- **chat → 事件**：`xiaoqing_chat` 的持久化任务落盘一个会话后，`memory/client.py` 的 `push_pending` 把近期历史里还没推送的消息作为事件交给 `memory.record`。幂等键是“重置代际 + 本地消息编号”，推过的键记在 `memory_outbox.json`；推送失败时留在本地，下一次持久化或 `xiaoqing_chat.memory_sync`（每小时 13、43 分）补推。
- **chat → 笔记**：回复投递后的生活记录抽取（`life/extract.py`）把她说出口的近况、打算、承诺（说了什么时候办的带 `due_at`）、往事和群友的未完话头写成笔记操作，连同还没推送的消息一次提交；每条自我记录都引用她这条发言的事件键，记忆插件核对出处确实是她自己发出的话。群里说的近况、打算、往事可以记进 `global`，私聊里说的只能记在这个私聊（`scopes.note_scope_for`，导入旧数据也一样）。
- **agent → 事件**：任务结束时 `xiaoqing_agent/memory.py` 写一条 `task` 事件（原话、补充、执行的命令和结局、最终回复、结局）。记忆插件收到 `task` 事件时自动留一条关于发起人的 `work.task` 笔记。
- **life → 笔记**：`xiaoqing_life` 的定时检查把游标之后的新经历、日记、查明白的事用稳定 ID 发布为 `episode` / `self.diary` / `world.learning`（`global`，来源记为网页文字或整理产出）。
- **夜间整理**：事件 → 笔记 → 页面，再核对、清理。
- **取用**：chat 每轮一次 `recall(purpose="reply")`；主动开口 `proactive`；agent 交接时取她的近况 `self`；agent 开新办事会话时 `task`，结果存进会话，会话内不变。

## 模块

| 模块 | 职责 |
|---|---|
| `main.py` | 入口：`init` / `shutdown`、四个服务回调（`record`、`recall`、`search`、`page`）、忘掉一个范围 `forget`、定时检查 `scheduled_tick`、`/mem` 命令；`MemoryRuntime` 持有存储和唯一的整理任务 |
| `config.py` | `config.plugins.xiaoqing_memory` 的解析与钳制；`reasoning` 路由的调用参数（`declare_route_defaults`） |
| `model.py` | 事件、笔记、页面的数据结构与 JSON 转换；类型、来源、可信度、用法、状态的取值；页面小节和字数上限 |
| `scopes.py` | 范围合法性；可见性（`note_visible`、`event_visible`、页面行 `line_visible`，整个插件只有这一处判断）；调用方规则（能写什么、作用范围怎么定，`request_scope`）；来源链检查 |
| `events.py` | 每个范围按月的 JSONL 事件日志：追加、幂等键去重、编号、读取时跳过坏行、按月删除 |
| `store.py` | 状态文件、按范围懒加载的笔记和页面、每日预算、统计、清空范围、忘掉的内容不被写回 |
| `ops.py` | `memory.record`：事件追加和笔记操作（新增、导入、更新、结束）的逐条核对 |
| `recall.py` | `memory.recall`：各段常驻块的选择、排序和预算，到期的事（话头和私聊里说好时间的承诺，`due_loop`），自我记录；自我页逐行给出（`self_lines`，见“关键约定”），群聊带话题词 |
| `search.py` | `memory.search`：按关键词、对象、类型查笔记、页面和事件 |
| `forget.py` | `/mem forget`：清空范围、删一个人、删指定笔记 |
| `topics.py` | 群里的话题词：清洗、按话题合并（用法取更谨慎的）、保留期和上限；回复时取这两三天可以自然提起的，主动开口时取还记着的全部 |
| `render.py` | 页面行和笔记写成给模型看的文字，标注用法、可信度和时间久了 |
| `text.py` | 共用的文字工具：空白归一、截断、相邻两字重合打分 |
| `commands.py` | `/mem` 的子命令解析和输出 |
| `consolidate/runner.py` | 整理编排：门控、预算、代际核对、四步的顺序和提交、统计 |
| `consolidate/extract.py` | 第一步：事件批次、写笔记的提示词、摘录和说话人核对、去重和改口；`person.work` / `group.work` 和同一对象的其他事实走同一条出处核对；群聊顺带产出话题词（出处必须是群友的消息） |
| `consolidate/pages.py` | 第二步：并页面的提示词、页面校验、确定性追加、失去依据的行 |
| `consolidate/verify.py` | 第三步：抽样、核对提示词、判断落到页面和笔记 |
| `consolidate/prune.py` | 第四步：到期、删除、对象上限、事件过期 |
| `consolidate/common.py` | 提示词版本、JSON 解析、事件写成行 |

## 关键约定

- **重建**。`/mem rebuild` 从笔记重写页面；笔记和页面记 `prompt_version`，改了提示词可以只重建旧版本的内容。`prompt_version` 小于当前版本的页面在夜里按 `max_page_rewrites` 的预算逐份重写（加了“在做的事”一节以后版本是 2）。
- **到期的事**。`due_loop` 给说话人一件可以接的事，返回的条目和 `memory.search` 的话头同一个形状（`loop_entry`）：`person.loop` 按话头的规则给“顺口问 / 对方在答”；在 `u<X>` 里、说话人是 X 时，这个范围里带 `data.due_at` 的有效 `self.promise` 也算，`promise` 为真、对方是 X、名字是 `counterpart`，只给“顺口问”，chat 记为已问（`data.loop = asked`）后不再给。
- **出处核对**。整理写的笔记引用事件编号并附逐字摘录，去掉全部空白后比较（`core.plugin_base.quote_in`）；她自己的记录引用她发出的那条消息；导入的旧数据记来源键、可信度为 `legacy`。
- **页面每行引用笔记**。读取时一行引用的笔记全部可见、至少一条有效、没有被撤回才显示；清理时依据都不在的行删掉。
- **取用不等磁盘**。`recall` 只读内存（首次加载除外）；取用次数只改内存，随定时检查和关闭落盘。
- **写入串行**。同一范围的写入经 `write:<范围>` 异步锁串行；整理经 `consolidate:<范围>` 锁，一个范围同时只有一次整理。
- **代际**。清空范围时代际加一；整理开始时记下代际，提交前核对，期间被清空的结果丢弃。所以清空后 `state.json` 里这个范围的一项留着（代际和编号这些计数），删掉它代际会回到 0，第一次清空前开始的整理就认不出来。chat 侧推送的幂等键也带重置代际，重置后的新消息照常写入。
- **删除连备份一起**。删笔记（`remove_notes`）、删页面（`drop_pages`）、去掉页面上的行（`scrub_pages`）、忘掉一个人和清空一个范围写文件时用 `write_with_backup`，`.bak` 和主文件是同一份；清空范围时 `global` 的笔记、页面和状态文件这个范围没有条目也整份重写，普通写入留在 `.bak` 里的上一代不会剩下。
- **删掉的内容不被写回**。删除后，正在等模型返回的整理和还没整理的旧消息稍后仍会写东西，`store.put_notes` 写入前用 `_from_forgotten_locked` 挡掉三种：
  - 笔记自己被忘掉的；
  - 它要替换的那条（`supersedes`）被忘掉的（改口时换了新 ID）；
  - 它说的是被忘掉的人，而且依据（`observed_at`，没有就用 `created_at`）早于忘掉的那一刻的。

  前两种靠进程内的短期标记 `store._forgotten`（范围和笔记 ID → 忘掉的时刻），保留一小时，整理的模型调用不会拖过这个时间，重启后失效。第三种记在范围状态的 `forgotten_subjects`（人物主体 → 忘掉的时刻），随 `state.json` 持久保存，他之后说的话照常记；清空整个范围时一并清掉。`put_page` 同样去掉引用了被忘掉笔记的行和简介，一点不剩就不写；清空范围时，`global` 里 `origin_scope` 是这个范围的自我记录，连同 `global` 页面上照它们写的行和简介一起去掉。
- **读不出输出的批次**。第一步（`runner.extract_scope`）读不出模型输出里的 JSON 对象时，这一批不算整理过：水位不动，在范围状态的 `unparsed`（`first_seq` 是这一批第一条事件的编号，`tries` 是同一批已连着读不出的次数）里记一次，这个范围这次整理在这一批停下，下次再试。`first_seq` 对得上才累加，连着第 3 次（`_UNPARSED_TRIES`）读不出时放过：水位前移到这一批末尾，`unparsed` 清空，继续后面的批。读出了对象（空对象表示这一批没有要记的）就正常前移并清掉 `unparsed`；统计里记 `extract.unparsed` 和 `extract.abandoned`。
- **自我页和网上生活按条目键去重**。`recall` 返回自我页时另按行给出 `self_lines`，每行带它引用的网上生活条目在 xiaoqing_life 里的键（`life_keys`）和是不是只引用了网上生活条目（`life_only`）；`life.turn_context` 交出细节的条目带同样的键（`shown_keys`）。聊天（`memory/client.py`）去掉 `life_only` 且键和 `shown_keys` 有交集的行：一行常概括好几条经历，其中一条这一轮已由 life 给了细节，这一行就先不放，细节以 life 给的为准。另有依据的行和一句话简介照常保留。

## 与 Core 和三个插件的桥

Core 的服务契约（`core/models.py`）固定了四条服务的所有者和调用方：

| 服务 | 调用方 |
|---|---|
| `memory.record` | `xiaoqing_chat`、`xiaoqing_agent`、`xiaoqing_life` |
| `memory.recall` | `xiaoqing_chat`、`xiaoqing_agent` |
| `memory.search` | `xiaoqing_chat` |
| `memory.page` | `xiaoqing_companion`、`pendo`（只接受用户主体） |

清空一个范围不是服务：`plugin.json` 的 `forget` 声明了入口 `main.forget(scope, context)`，有人 `/xc 重置` 时 Core 和别的插件一起调用它（`core/app_forget.py`），清不掉的由 Core 记下重试。

`core/capabilities.py` 的 `MemoryService` 把调用方名字、主体类型和主体所在的范围（群聊 `g<群号>`，私聊 `u<QQ号>`，系统主体为空）写进载荷，覆盖调用方填的同名字段；只声明了的方法可用。用户主体发起的调用，作用范围必须等于主体所在的范围（不填就用它）；系统主体（定时任务）按调用方声明的范围执行；life 只能用 `global`。插件里用 `context.capabilities.memory`。

各调用方的接入点：

| 插件 | 位置 |
|---|---|
| `xiaoqing_chat` | `memory/client.py`（推送、取用、检索）、`memory/legacy.py`（旧数据导入）、`task_scheduler.schedule_memory_persist`、`reply_plan.recall_for_reply`、`life/extract.py`、`post_reply_tasks._settle_surfaced_open_loop`、`life/proactive.py`、`life/proactive_private.py`、`agent_bridge._agent_recent_self`、`planning/pfc_engine._fetch_pfc_knowledge`、`commands.handle_memory` |
| `xiaoqing_companion` | `main._status_text`（`/companion status` 的记忆页） |
| `pendo` | `web/api/xiaoqing.py`（“小青”页的记忆页） |
| `xiaoqing_agent` | `memory.py`；`runtime._prepare` 开新会话时取一次，存进 `Session.memory`；`runtime._run` 收尾时写 `task` 事件 |
| `xiaoqing_life` | `memory_bridge.py`；`main.scheduled_tick` 每次检查后发布 |

## 验证

- 单元与契约测试：`tests/plugins/xiaoqing_memory/`、`tests/core/test_app_memory_capabilities.py`，以及三个调用方各自的 `test_*memory*` 测试。
- 评测：`scripts/chat_eval` 的 `memory` 组；进程内驱动经 `MemoryBridge` 接上真的记忆插件并按 Core 的方式写入调用方和范围，剧本里的 `consolidate()` 立刻整理一次。
- 回放：`python -m scripts.chat_eval consolidate`（代码在 `scripts/chat_eval/plugin_runs.py`）在数据副本上跑迁移和整理。
