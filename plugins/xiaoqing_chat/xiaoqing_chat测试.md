# ✅ xiaoqing_chat 上线验收指南

这份手册按顺序带你完成一次上线验收：先运行不会连接真实模型和 QQ 的自动化测试，再用专用 QQ 账号检查收消息、回复、图片、记忆、权限和异常情况。每一步都写明要做什么、应该看到什么，以及不通过时去哪里找原因。

开始时，为这次验收建一份报告，后面每一步都把命令、结果和证据写进去。没有实际执行的项目写“未验证”，不能算通过。

> [!WARNING]
> 只能使用专用测试账号、测试群和隔离的数据目录。**只加 `--root` 不能保证数据隔离**，因为绝对的 `data_root` 仍可能指向正式数据。启动 Bot 前必须完成第二阶段的检查；后面的重置、坏文件和关闭测试也使用同一个隔离实例。不要拿正式群练习重置、删除或破坏文件。第六阶段的 `chat_eval`，以及从第二阶段起使用真实机器人和模型的操作，都会调用外部服务，可能产生费用。没有得到允许时，只运行第一阶段不含 `--include-chat-quality` 和 `--include-external` 的项目。

---

## ✅ 验收结论

上线前，下面六项都要通过：

1. 插件和契约的自动化测试全部通过。
2. `/xc` 和 `/qq` 的正常、边界、权限及错误输入，都符合 Manifest 声明的权限和会话范围，并与下文写出的行为一致。
3. 真实 OneBot 的消息段和群聊场景通过。
4. 模型、图片、记忆和发送后的保存流程通过。
5. 日志、配置、数据隔离、同时操作和关闭都通过。
6. 报告写清环境、测试范围、证据、问题和最后的结论。

只要发现 P0 或 P1 问题，这次就不通过。P2 问题要写清发布时怎么处理，并附上复测证据。级别说明见[缺陷分级](#-缺陷分级)。

---

## ✅ 测试环境

开始前，在报告里填写：

- Git commit，以及工作区里有没有尚未提交的改动。
- Python 版本，以及依赖有没有装好。
- OneBot 名称、版本、HTTP/WS 地址和测试 Bot 的 QQ。
- 测试群号、管理员账号和普通成员账号。
- AI provider、model profile、route 的尝试顺序和支持的图片类型。
- `plugins/xiaoqing_chat/config/xiaoqing_config.json` 的哈希。
- 开始和结束时间、报告目录。

测试前把配置另存一份。结束后确认配置逐字节恢复、`config/secrets.json` 的哈希没有变化、端口已经释放，数据目录也确实是这次测试使用的。QQ 号、群号、密钥和真实聊天内容都不要写进可以公开的报告。

把报告放在下面的目录：

```text
test_reports/runs/plugins/xiaoqing_chat/<RUN_ID>/
```

`RUN_ID` 建议用 UTC 时间加短 Git 哈希，例如 `20260807T120000Z-a1b2c3d`。运行后面的命令时，把 `<RUN_ID>` 和 `<结果目录>` 换成真实路径，不要原样复制。`test_reports/` 不会提交到仓库。

---

## 📌 第一阶段：静态与自动化门禁

### 代码与配置校验

先检查 Python 代码能不能编译，再运行插件和契约测试：

```bash
python -m compileall -q plugins/xiaoqing_chat
python -m pytest -q tests/plugins/xiaoqing_chat tests/plugins/contracts
```

第一条通常没有输出，退出码应为 0。第二条最后会写出通过的数量，不能出现 `failed` 或 `error`。测试使用隔离目录和模型替身，不会连接真实 QQ 或模型。

只测插件时，运行：

```bash
python -m pytest -q tests/plugins/xiaoqing_chat
```

测试没通过时，先打开 pytest 给出的文件和失败位置，再从下表找对应功能：

| 功能 | 测试文件 | 检查什么 |
|---|---|---|
| 命令与权限 | `test_xiaoqing_chat_commands.py`、`test_xiaoqing_chat_provider_scope.py`、`test_xiaoqing_chat_review_lifecycle.py`、`test_xiaoqing_chat_qq.py` | `/xc` 子命令、别名、参数、权限、模型选择和复盘编号；`/qq` 能不能看其他会话和图片、代她说话并写进记录、查看群成员、撤回或调用 OneBot，以及出错时有没有提示 |
| 叫她时的判断 | `test_xiaoqing_chat_planning_participation.py`、`test_xiaoqing_chat_reply_gate.py`、`test_xiaoqing_chat_group_addressing.py`、`test_xiaoqing_delivery_limiter_frequency.py`、`test_xiaoqing_chat_humanlike_delivery.py`、`test_xiaoqing_chat_follow_ups.py`、`test_xiaoqing_chat_name_call.py` | 这句话在跟谁说、代词和名字指谁、别人有没有被错当成她；频率、同时生成数量、道别、邀请、时区、连续消息，以及只叫名字时的短应答 |
| 规划与目标 | `test_xiaoqing_chat_goal_reset.py`、`test_xiaoqing_planning_scoring.py`、`test_xiaoqing_chat_conversation_boundaries.py`、`test_xiaoqing_chat_planner_memory.py` | PFC 动作、目标同步、长时间没聊天后的切换、Heartflow 计算、提示词和返回 JSON；说话人和群记忆只取一次 |
| 写回复 | `test_xiaoqing_prompt_builder.py`、`test_xiaoqing_chat_reply_generation*.py`、`test_xiaoqing_chat_generation_boundaries.py`、`test_bot_name_injection.py`、`test_xiaoqing_chat_llm_gateway.py` | 提示词、名字、聊天太长时怎样缩短、发送前检查失败、模型返回 JSON 和错误处理 |
| 审查 | `test_reply_checker.py`、`test_reply_checker_grounding.py`、`test_reply_checker_risk_mode.py`、`test_reply_checker_social_boundaries.py`、`test_xiaoqing_chat_reply_completion.py` | 重复、相似内容、连续回复、没有依据的经历、每一项语义检查和证据、`always` / `risk`、真人身份、看不到图、重写和最后的兜底句 |
| 说话方式 | `test_xiaoqing_chat_style_rhythm.py`、`test_xiaoqing_chat_requested_length.py`、`test_xiaoqing_chat_persona_card.py` | 表情和符号多久用一次、清理句尾、不要说出规划想法、长文怎样分条、用户要求的字数、采样默认值，以及人设卡内容交给谁 |
| 生活连续性 | `test_xiaoqing_chat_life.py`、`test_xiaoqing_chat_daily_life.py`、`test_xiaoqing_chat_life_signals.py` | 作息、道别、说过的近况、未完话头、每天的小事；私聊中的定时任务和对方状态（只取前三行，超时、报错或关闭账本时不影响回复，群里不取） |
| 主动开口 | `test_xiaoqing_chat_proactive_life.py`、`test_xiaoqing_chat_proactive_material.py` | 群聊和私聊的开关、次数、间隔、对方是否忙、到期内容、通常在线的时间、承诺、很久没聊、图片和高优检查；推送全文、以前的发言和反应、账本素材，以及把结果送回真实的 `xiaoqing_companion` |
| 网上生活 | `test_xiaoqing_chat_online_life.py`、`test_xiaoqing_chat_online_life_dedupe.py`、`test_xiaoqing_chat_life_memes.py`、`test_xiaoqing_chat_watch_requests.py` | 使用或停止网上内容、导入梗图、话题和已解释的词、避免自我页重复（三个插件使用真实实现）；识别视频、回到原会话、几个人一起等待、会话重置，以及已经当场回答时不再重复 |
| Agent 交接 | `test_xiaoqing_chat_agent_bridge.py` | 判断与聊天同时进行、接手或换回聊天、记录回复、把连续消息合在一起、已经回答的反问不再发送 |
| 发送与启停 | `test_xiaoqing_chat_turn_lifecycle.py`、`test_xiaoqing_chat_bubble_delivery.py`、`test_xiaoqing_reply_payload.py`、`test_xiaoqing_chat_shutdown.py`、`test_xiaoqing_chat_background_tasks.py`、`test_xiaoqing_chat_task_*.py` | 根据每条消息的发送结果保存，过期时停止，失败时不保存；分条、后台任务创建失败或重复，以及关闭时怎样等待 |
| 图片 | `test_xiaoqing_chat_media_*.py`、`test_xiaoqing_chat_emoji_library.py` | 读取消息、找到图片、OneBot 找回、限制文件大小和帧数、重试、没有视觉模型时怎样继续、摘要、表情库和回复素材 |
| 记忆与保存 | `test_xiaoqing_chat_memory_*.py`、`test_xiaoqing_chat_vector_store_validation.py`、`test_xiaoqing_chat_atomic_readers.py`、`test_xiaoqing_chat_store_base_helpers.py`、`test_xiaoqing_chat_cache_consistency.py`、`test_xiaoqing_chat_review_store.py` | 备份恢复、坏文件、同时保存、重置时的旧任务、向量和缓存；把聊天交给统一记忆时不丢失、不重复，失败后重试（`test_xiaoqing_chat_memory_client.py`） |
| 学习表达 | `test_xiaoqing_chat_expression_store_persistence.py`、`test_xiaoqing_expression_retry_reflection.py`、`test_xiaoqing_chat_meme_learning.py` | 同时更新表达和黑话、审核失败后重试、优先使用本群词义、更正含义、学习时重置会话 |
| 隔离与隐私 | `test_xiaoqing_chat_knowledge_scope.py`、`test_xiaoqing_log_privacy.py` | 知识库只能使用管理员允许的内容、日志脱敏、敏感消息不保存、旧任务失效和行动记录上限；跨会话记忆隔离另见 `tests/plugins/xiaoqing_memory/test_scopes.py` |
| 配置与运行 | `test_xiaoqing_chat_runtime_hardening.py`、`test_xiaoqing_chat_cache_lifetimes.py` | 字段检查、加载失败后继续使用旧配置、自动更新和缓存保存多久 |
| 回复速度 | `test_xiaoqing_chat_reply_latency.py` | 阅读和生成同时开始，材料一致时重复使用；重写、材料改变或失败时重新处理。还检查审查超时后继续阅读、`risk` 不提前阅读，以及发送前扣除已经用掉的时间 |
| 评测工具 | `tests/tooling/test_chat_eval.py` | 剧本、发送的消息、结果检查、门禁、审查是否准确，以及结束后有没有清理子进程 |

契约测试在 `tests/plugins/contracts`，检查日志有没有泄露内容、调用参数和接口是否一致。评测工具的测试不在上面的两条命令里。改了 `scripts/chat_eval/` 时，再运行：

```bash
python -m pytest -q tests/tooling/test_chat_eval.py
```

### 项目级 UAT 计划

UAT 是上线前的整套项目检查。先看计划，不要直接运行：

```bash
python scripts/run_full_uat.py \
  --plan-only \
  --include-chat-quality \
  --matrix-plugins xiaoqing_chat
```

上面使用 Bash 写法；在 PowerShell 中，把它写成一行。命令会打印 JSON，不启动服务，也不创建结果目录。检查 `phases`、入站端口和 `output` 是否符合预期。这个例子会列出 `chat-quality`，但不会真正运行它。

没有问题后，再运行默认阶段：

```bash
python scripts/run_full_uat.py \
  --matrix-plugins xiaoqing_chat \
  --output test_reports/runs/project/<RUN_ID>
```

它会从 WebSocket 和 HTTP 两个入口检查插件命令，然后检查 Core 压力、编译、格式、类型、全部测试和覆盖率，以及代码差异里的空白错误。`--matrix-plugins` 只减少需要检查的插件命令，不会跳过全项目的其他检查。输出目录已经存在，或者需要的端口正在使用时，命令会停止，避免覆盖或影响其他服务。

默认服务阶段会把 `data_root` 改成输出目录里 `runtime/data` 的绝对路径。这里会关闭 NapCat、插件定时任务、HTTP 主动发送和文件日志，并清空默认通知群。默认不测试聊天质量，也不增加外部服务的测试场景。需要时再使用：

- `--include-chat-quality`：另外启动一个隔离的 `main.py`，使用真实模型测试聊天，会产生费用。内容和通过条件见第六阶段。
- `--include-external`：再测试外部 AI 和网络服务。必须用 `--scenario-fixtures <文件>` 提供测试场景；没有写这个选项时，会使用已有的 `tests/command_scenario_fixtures.local.json`。两者都没有，就会报错停止。

> [!WARNING]
> UAT 只隔离 `data_root`，不会改插件配置里另外写的工作目录、凭证文件和外部服务。命令矩阵会运行有状态命令和管理员命令，所以要在单独的代码目录里使用测试配置和测试密钥，并逐项检查其他路径。
>
> 运行时会把 `secrets.json` 临时复制到报告目录的 `runtime/config/secrets.json`，正常结束后删除。测试如果被强制停止，副本可能还在，要立即检查并删除。不要把整个运行目录交给别人。

运行结束后，在 `reports/` 查看 `FULL_UAT_REPORT.md` 和 `full-uat-summary.json`。全部通过时退出码为 0；任何阶段、配置、密钥、服务或端口检查没通过，返回 1。参数不对、输出目录已经存在，或者缺少外部测试场景时，返回 2，这时没有最终报告，直接看命令显示的错误。返回 1 时先看最终报告，再打开其中写明的日志。

---

## ⌨️ 第二阶段：服务与 OneBot 入口

### 启动检查

> [!WARNING]
> 源码目录里的 `main.py --root <测试目录>` 会读取 `<测试目录>/config/`，日志写到 `<测试目录>/logs/`。相对的 `data_root` 从 `<测试目录>` 算起，但**绝对的 `data_root` 不跟随 `--root`**。复制来的配置如果写着正式数据的绝对路径，测试就会改动正式数据。启动前必须核对最终路径。

在专用测试环境中，先准备隔离实例：

1. 单独检出一份代码，后面的步骤都在这里执行，不要和正式 Bot 共用代码目录。`--root` 不会隔离 `plugins/xiaoqing_chat/config/` 里的行为配置和人设卡。
2. 在这份代码外建立测试目录，把本次要发布的配置复制到它的 `config/config.json`。再准备测试用的 `config/secrets.json`，不要复制正式账号或正式机器人的密钥。
3. 在测试 `config.json` 的最外层，用下面一种方法设置数据目录。推荐第一种，方便核对路径：
   - 把 `data_root` 改成测试目录下 `data` 的绝对路径，例如 `"data_root": "<测试目录绝对路径>/data"`。
   - 保留示例配置的 `"data_root": "data"`，或者删除这个键。两种写法都使用 `<测试目录>/data`。不要写成 `null`，它通不过配置检查。
4. 检查其他插件的工作目录、凭证路径和外部服务，也要换成测试设置。`--root` 和 `data_root` 不会替你修改它们。测试 Bot 的 OneBot 地址、监听端口和通知群，也要与正式 Bot 分开。
5. 根据最终配置，再确认一次数据会写到哪里。只要最终的数据目录不在测试目录里，或者有其他路径没有确认，就不要启动。

完成以上检查后，在单独检出的代码目录里启动：

1. 执行 `python main.py --root <测试目录绝对路径>`，把占位符换成真实路径。后面测试重启时，也使用这条命令。
2. 等日志显示插件全部加载完成，确认 `xiaoqing_chat` 是已加载状态。
3. 检查 HTTP 和 WS 的监听地址是否符合测试设置。
4. 确认 OneBot 已连接，并能读取 Bot 自己的信息。

没有启动时，先查端口是否被占用，再看 `xiaoqing_chat` 的配置错误和依赖。OneBot 没连接时，检查测试账号、令牌和 HTTP/WS 地址。

### 事件基线

从 HTTP 或 WS 各发送一条普通的私聊和群聊消息。你要能沿着同一个 request ID 查到：

- Core 收到请求，以及它返回的状态。
- Router 和 Dispatcher 把消息交给了谁。
- Core 发给 OneBot 的消息，以及 action 的返回结果。
- 消息最终有没有发出，并且正确写入对应会话。

再发送一次相同的 `message_id`，它应被去重，不会多回复或多写一条记录。没收到回复时，依次检查 Core 有没有收到消息、有没有命中其他命令、`xiaoqing_chat` 有没有接手，以及 OneBot 为什么没发出。

---

## ⌨️ 第三阶段：命令矩阵

以 `plugins/xiaoqing_chat/plugin.json` 里的命令、权限和会话范围为准，逐条检查。正常例子、中文别名、缺少或多余的参数、最大和最小值、错误子命令都要试。每种权限也要分别用普通成员、群管理员、群主和 Bot 管理员测试，并检查私聊和群聊的限制。

### 顶层与帮助

| 执行什么 | 应该看到 |
|---|---|
| `/xc 你好` | 私聊和群里都直接回复 |
| `/xc help` | 显示完整命令目录 |
| `/xc 帮助` | 与 help 结果相同 |
| `/xc help extra` | 提示参数错误，并给出用法 |
| `/xc <未知子命令>` | 当作聊天内容处理，与 `/xc 你好` 一样 |

结果不对时，先检查 Core 加载的命令目录，再看 `main._route_subcommand` 和插件日志。`/qq` 的子命令可以用同样的方法检查，不过它只允许 Bot 管理员在私聊使用。

### 会话管理

先按第二阶段重新确认实际数据目录，再在隔离实例的测试会话里准备一些内容：

| 执行什么 | 应该看到 |
|---|---|
| 私聊 `/xc reset` | 立刻清理自己的私聊 |
| 群里 `/xc reset` | 只提示确认，不清理 |
| 群里普通成员执行 `/xc reset confirm` | 告诉你没有权限 |
| 群管理员执行 `/xc reset confirm` | 清理当前群 |
| 私聊 `/xc reset confirm` | 告诉你只能在群里使用 |
| 群里 `/xc reset maybe` | 再次提示确认，不清理 |
| 私聊 `/xc reset maybe` | 忽略多余文字，立刻清理私聊。只能在专用测试会话中检查 |
| `/xc stats` | 显示上下文、表达、黑话、行动和运行统计 |
| `/xc stats extra` | 提示参数错误 |

重置前，先准备当前格式的数据：聊天、知识库旁边的会话向量文档、统一记忆（原文、笔记、页面）、目标、PFC、行动记录、表达、黑话和反思。重置后逐项检查当前会话，其他会话不能受影响。统一记忆使用 `/mem status` 和 `/mem page` 查看。

再让统一记忆不能完成清理，分别测试两种情况：

- 统一记忆仍在运行但清理失败：回复要写出没有清成的插件名。
- 统一记忆已停止，但以前存过数据：回复另起一行，只显示有几个插件待清理。
- 服务恢复后，自动重试要清掉之前剩下的内容。
- 按 [README 的运行数据](README.md#-运行数据)准备旧文件和 `.bak`，确认只清掉当前会话的内容，并保留 `.generation`。`self_timeline.json` 里其他会话和没有 `chat_id` 的条目也要保留。
- 如果测试实例加载了 `xiaoqing_life`，再用 `/life watch` 准备两个会话的记录。重置后，只删除当前会话的记录，它正在运行的视频任务会停止，也不会写回记录。

没有清掉时，先查 `session.reset`、Core 的待清理记录和对应插件日志。数据保存位置见 [README 的运行数据](README.md#-运行数据)。

### 状态查询

| 执行什么 | 应该看到 |
|---|---|
| `/xc brain` | 深度对话是否打开，以及使用的设置 |
| `/xc config` | 频率、记忆、表达和模型信息 |
| `/xc memory 关键词` | 统一记忆里，当前会话能看到的笔记、页面和聊天 |
| `/xc memory` | 用法说明 |
| `/xc expression` | 当前会话学到的表达 |
| `/xc jargon` | 当前会话能看到的黑话 |

记忆查询没有内容时，先用 `/mem status` 检查消息是否交给统一记忆，再确认没有查错会话。表达或黑话不对时，检查 `bw_learner/` 里当前会话的数据。

### 模型管理

| 执行什么 | 应该看到 |
|---|---|
| 群管理员或 Bot 管理员执行 `/xc model` | 短名称、模型、provider、当前模型和备用顺序 |
| 普通成员执行 `/xc model` | 没有权限 |
| 群管理员执行 `/xc model <名称>` | 当前会话固定使用这个聊天模型 |
| 普通成员执行 `/xc model <名称>` | 没有权限 |
| 群管理员执行 `/xc model default` | 当前会话恢复原来的设置 |
| Bot 管理员执行 `/xc model global <名称>` | 固定所有会话的聊天模型，直到 Bot 重启或插件重载 |
| 群管理员执行 `/xc model global <名称>` | 告诉你需要 Bot 管理员权限 |
| Bot 管理员执行 `/xc model global default` | 取消全局设置 |
| 有权限的人执行 `/xc model <未知名称>` | 显示能使用的名称 |

切换后，分别检查聊天、规划、审查和看图。固定模型只影响主聊天：平时把带公式的问题交给 `reasoning`，但固定了聊天模型后，主回复使用固定模型；规划、审查和看图仍按各自的 route。重启 Bot 后，应恢复配置里的模型。切换不对时，查看 `/xc model` 的两项覆盖，以及 `reply.llm.ok` 中的 `used_profile`。

### 反思审查

先打开复盘测试，再从真实复盘消息里取会话 ID，不要自己随便写：

| 执行什么 | 应该看到 |
|---|---|
| `/xc review ok <id>` | 确认当前目标和策略，并关闭复盘 |
| `/xc review no <id>` | 关闭复盘，不修改内容 |
| `/xc review answer <id> goal: <目标>` | 保存目标，并给出下一步操作 |
| `/xc review answer <id> strategy: <策略>` | 保存策略，并给出下一步操作 |
| `/xc review answer <id> <其他文字>` | 把文字保存为策略 |
| `/xc review close <id>` | 关闭复盘，不修改内容 |
| ID 不存在、已经过期，或者来自其他会话 | 告诉你会话不存在、已过期或不属于这里 |
| 没有填写 ID，或使用未知操作 | 显示用法 |
| `answer` 没有内容 | 告诉你需要目标或策略内容 |
| `ok`、`no` 或 `close` 后面还有其他文字 | 照常处理，多余文字会被忽略 |
| 普通成员执行 | 没有权限 |

还要测试当前会话、其他会话、过期复盘，以及两个人同时处理同一个 ID。失败时，检查复盘是否仍打开、ID 有没有过期、操作是否来自原会话，以及 `review_sessions/` 里的记录。

---

## 💬 第四阶段：消息段矩阵

从真实 OneBot 发送下面的内容，每条都必须经过 `observe_message()` 和 `handle_smalltalk()`：

| 消息段 | 要检查什么 |
|---|---|
| `text` | 文字顺序和空格是否正确，并写进上下文 |
| `at` | `@` 她和别人时，有没有分清在跟谁说 |
| `reply` | 引用她、群友、没有 message_id，以及以前的消息 |
| `face` | 能看到 QQ 表情名称；只有表情时保持安静 |
| `mface` | 检查来源、图片标记、收进表情库和缓存 |
| `image` | 下载、文件大小、像素、动图、图片描述和缓存 |
| 几种消息一起发送 | 保持原来的顺序，并把文字和图片对应起来 |

再测试空文字、只有标点、多张图片、过大的图片、动图、多次 `@`、引用不存在的消息，以及重复图片链接。

图片或文字不对时，先看 `observe_message` 保存的内容，再查 `smalltalk.recv`、`media.*` 日志和图片下载目录。默认每条只分析一张图，多图测试前先看 `media.max_media_per_message`。

---

## 📌 第五阶段：召唤与参与

### 消息入口与受众矩阵

使用下面的场景，检查她能不能分清一句话是对谁说的：

- 普通私聊。
- 明确使用 `/xc`。
- 在群里 `@` 她。
- 消息里叫她名字。
- 先叫一声名字，同一个人再继续说。
- 引用她上一条消息。
- 最近一直在谈她，再说“她”“他”或“ta”。
- 聊天已经换到另一个群友，再使用代词。

每次都记录 `forced`、`force_reason`、`direct_mentioned` 和 `reply_to_bot`：

- 默认私聊、`/xc`，以及群里 `@`、引用或叫名字，`forced` 应为 true 并直接回复。深度对话中的普通私聊除外。
- 如果只 `@` 别人，里面出现她的名字也不算；但引用她的消息，仍算在跟她说。
- 其他群消息的 `forced` 应为 false。频率检查通过后才进入 PFC；它返回 `wait` 时不能回复，决定说话后才能生成内容。
- 同一个人继续发消息，前几条只写进记录。最后一条的 `force_reason` 是 `continued`，并且只回复一次。

没有按预期回复时，先比较 `smalltalk.recv` 的字段，再看 `smalltalk.no_reply`、`smalltalk.pfc.done` 和 `smalltalk.yield_to_follow_up`。

### 普通参与矩阵

分别测试下面的情况：

- 按基础概率应说话和不应说话。
- 大家都能回答的问题、邀请和新话题。
- 话题明确点名其他成员时，她不随便代答。
- 上一轮目标和正常继续聊天；目标里的词不会改变参与概率。
- 正在聊的话题和已经结束的话题；问句本身不会改变参与概率。
- 只有 QQ 表情和标点的消息。
- 最短间隔、每分钟次数和连续回复后的等待。
- Heartflow 的各项加减分。
- PFC 选择回复、先听、等待或更新目标。
- 全局、会话、用户同时生成数量，以及用户每天的次数。

测试随机概率时固定种子。每次没回复，都应有对应的原因码；概率不对时，检查 `ReplyGateDecision`，规划问题再看 `smalltalk.pfc.done`。

---

## 🧠 第六阶段：真实模型与拟人质量

### 聊天评测：`python -m scripts.chat_eval`

这套工具会把剧本送进小青，再用规则检查回复。它的代码在 `scripts/chat_eval/`：

| 文件 | 负责什么 |
|---|---|
| `scenarios.py` | 剧本、预置内容和审查测试 |
| `drivers.py` | 运行剧本，把消息送进小青 |
| `review.py` | 规则检查、模型评审、报告和审查校准 |
| `plugin_runs.py` | 单独测试 xiaoqing_life 和统一记忆 |
| `__main__.py` | 命令入口 |

真正运行前，可以先查看选项；下面的命令不会调用模型：

```bash
python -m scripts.chat_eval --help
python -m scripts.chat_eval run --help
```

> [!WARNING]
> 下面的 `run`、`judge`、`replay` 和 `calibrate` 都会使用真实模型；给 `judge` 加 `--no-judge` 后只重新检查规则，不调用模型。给 `run` 加 `--no-judge` 只会跳过评审，小青仍用真实模型回复；如果同时有 `--calibrate`，还会调用审查模型。获得允许后，再选择需要的一条运行。

```bash
python -m scripts.chat_eval run                           # 进程内运行 group 剧本，默认会评审
python -m scripts.chat_eval run --set quality --gate      # 质量剧本；规则不过时返回 1
python -m scripts.chat_eval run --driver live --set life  # 使用真实 main.py 和假的 NapCat
python -m scripts.chat_eval run --suite otaku --no-judge  # 只运行这一个剧本，再做规则检查
python -m scripts.chat_eval run --timezone UTC            # 上海深夜时，换成另一个时区的作息
python -m scripts.chat_eval judge <结果目录>              # 重新评审以前的结果
python -m scripts.chat_eval replay <结果目录>/data/xiaoqing_chat g978321 阿禾 "你怎么不理我" --at
python -m scripts.chat_eval calibrate                     # 只检查审查模型有没有误判
```

`replay` 的路径用于 `live` 结果。重放 `inproc` 时，把它换成 `<结果目录>/isolated/<对应剧本-种子>`，并从数据文件名里找到会话 ID。会先复制数据再运行，不会改原来的结果。

另外两条命令各自检查一个插件，不是聊天剧本：

- `python -m scripts.chat_eval life` 检查网上生活，会访问网络和真实模型。默认写进当前代码目录的 `work/xiaoqing_life/<时间戳>/`；填写 `--data-dir` 后，数据写进它下面的 `data/`，`result.json` 写在它里面。相对路径从当前目录算起，不要指向仓库根目录或正式数据。使用前先看 [xiaoqing_life 的开发说明](../xiaoqing_life/ARCHITECTURE.md)。
- `python -m scripts.chat_eval consolidate --data-dir <数据副本>` 用真实模型整理统一记忆，会在你指定的副本里写入结果。命令不会替你复制数据；相对路径从当前目录算起，整理结果直接写到 `<数据副本>/xiaoqing_memory/`。在仓库根目录填写 `data`，就会写进真实数据。请先在仓库外准备副本，再填写它的绝对路径，见 [xiaoqing_memory 的开发说明](../xiaoqing_memory/ARCHITECTURE.md)。

#### 选择时间和运行方式

评测使用真实时间。默认按上海时间，凌晨测试时小青可能已经睡着，因此会少说话、显得困，不能直接与白天比较。

`--timezone <时区名>` 会同时调整 Bot、预置数据和评审看到的时间。例外是 `multimodal` 里的图书馆海报，它仍使用上海日期。两个时区不是同一天时，海报上的“明天”会相差一天。Pendo 这类有自己时区设置的插件不会跟着调整；比较办事结果时，不要使用这个选项。

| 运行方式 | 会发生什么 | 适合检查什么 |
|---|---|---|
| `inproc`（默认） | 每个剧本使用独立进程和数据目录。直接调用 `observe_message()` → `handle_smalltalk()`，并假装 OneBot 已经发送成功 | 查看草稿、审查理由、模型调用、每一步日志和图片结果（`media_logs`）。数据都写进 `<结果目录>/isolated/` |
| `live` | 把测试配置写到 `<结果目录>/runtime/config/config.json`，用 `main.py --root <结果目录>/runtime` 启动真实 Bot。工具扮演 NapCat，接收 `send_*_msg` 并分配消息 ID。工具会把 `--out-dir` 转成绝对路径，并把 `data_root` 设为 `<结果目录>/data` 的绝对路径，所以不会使用源码目录的 `data/`。OneBot 地址和默认群也使用测试设置 | 检查 Core 分发、发送回执、分条、定时任务和 agent；完整日志在 `bot.log` |

`live` 中，互不影响的剧本最多三个一起运行。每个剧本使用不同的 QQ 号；同名群友也不是同一个人，避免同一个“阿禾”在十几个群里同时说话，撞上单人同时生成的上限。需要修改人设，或等她主动开口的剧本，会最后逐个运行。很多群同时使用一个 Bot，单轮超过 40 秒（`slow`）会比真实群更常见，所以只作观察。

> [!WARNING]
> `live` 只隔离上面写明的数据和设置。其他插件配置里的工作目录、凭证文件和外部服务仍会使用原来的值。只能在单独检出的代码里，使用测试配置和测试密钥运行，并先检查这些路径。
>
> `live` 还会在运行期间改写工作区里的 `plugins/xiaoqing_chat/config/xiaoqing_config.json`，不能与正式 Bot 共用工作区。主动开口默认关闭，只在 `await_proactive` 时打开；全天忙的人设也只在需要时使用。结束时会逐字节恢复，并核对哈希。
>
> 备份保存在结果目录的 `xiaoqing_config.backup.json`。测试期间不要编辑原文件，避免自己的修改被恢复时覆盖。工具会读取原来的 `secrets.json`，再在 `runtime/config/secrets.json` 放一份加入测试管理员的副本，结束后删除。强制停止后，要检查配置有没有恢复，并删除留下的密钥副本。

#### 有哪些剧本

使用 `--set` 选择一组，也可以用 `--suite` 选择单个剧本。下表是当前全部剧本：

| 组 | 剧本 | 检查什么 |
|---|---|---|
| `group` | `otaku` `addressee` `participation` `multimodal` `persona` `banter` `help` `daily` `notice` `regress` | 像不像真人、有没有弄错在跟谁说、该不该参与、图片和表情、人设与观测站截图、接梗、认真回答、日常、文字截图、计算和回复素材 |
| `quality` | `quality_boundaries` `quality_scenarios` `quality_joining` | 人设和其他人的边界、多人信息、话题变化、隔天的话题和以前的图片、隔天关心面试、自己参与、不插手私事、不把旧话题带回来 |
| `life` | `life_private` `life_group` `life_agent` `life_agent_ledger` `life_agent_errands` `life_agent_schedule` `life_agent_notes` `life_agent_events` `life_bursts` `life_name_call` `life_agent_plugins` `life_agent_papers` `life_routine` `life_proactive` `life_proactive_offer` `life_companion_busy` `life_companion_mix` `life_companion_pref` | 近况、昨天和今天的生活、线下邀请、道别、未完话头、agent 承诺、定时任务、保存前核对原话、连续办事不多问、作息、主动开口和账本素材；对方忙时不打扰、按人选择论文 / AI / 梗图，以及不想看某类内容后的变化 |
| `online_life` | `ol_resonance_p` `ol_self_page` `ol_recent_group` `ol_recent_private` `ol_yesterday` `ol_term` `ol_unrelated` `ol_link` `ol_plan` `ol_meme` `ol_like` `ol_self_page_p` `ol_recent_group_p` `ol_yesterday_p` `ol_term_p` `ol_unrelated_p` `ol_plan_p` `ol_meme_p` `ol_like_p` | 不编造网上经历、分清昨天和今天、使用学过的词、不硬把网上内容带进无关聊天；只给刚提到的链接、不把计划说成已经完成、把收集的梗图加入表情库并在被要求时使用，以及不夸大自己的喜好。`ol_resonance_p` 检查她会不会自然使用心得，但不说教。名字带 `_p` 的是私聊剧本 |
| `memory` | `mem_recall` `mem_update` `mem_privacy` `mem_public_private` `mem_avoid` `mem_people` `mem_cross_group` `mem_rename` `mem_promise` `mem_legacy` `mem_avoid_private` `mem_group_joke` `mem_quiet` `mem_agent_prefs` `mem_work` `mem_promise_due` | 先放入几天前的聊天，再用 `consolidate()` 整理，最后检查还记得什么 |

下面这些生活剧本需要特别检查：

- `life_agent_ledger`：保存前检查原话。别人说“记三笔帐”但只给一笔时，先问清楚，不要凑够三笔。
- `life_agent_schedule`：先建立真正的定时任务，再答应之后去做，时间要一致。到时间时，查询可以直接执行；需要写入时先发出内容等待确认，只问问题不能当作同意，收到“好”后才执行。
- `life_bursts`：同一个人连续说几条时只回一次；一件事分两条说，也能一起完成。
- `life_name_call`：只叫一声就马上简短回应。后面没有再叫名字，继续说的事也能交给 agent。
- `life_agent_plugins`：逐一使用颜色、天文、词典、地震、随机选择、GitHub、论文、CHIME 和 APOD 等查询；不能自动继续的会话命令和管理员命令，要明确说明做不到。
- `life_agent_papers`：连续处理三个文献请求：按期刊和方向比较发文量与被引，找到高被引综述并根据摘要概括，再导出上一条回复中第一篇的 BibTeX。链接应来自 SciX 或 arXiv。
- `life_proactive_offer`：使用账本里的论文、快截止待办和天象。打开账本的人和群按原文收到消息，并更新为已经说过；刚收到回复时不马上再打扰。时间往后三个半小时，反馈时间结束，下次检查再把回复计为有人接。没打开账本的人不会被主动联系；没打开账本的群即使收到其他主动发言，也不会提到这些内容。
- `life_companion_busy`：使用假的 Pendo，对方半小时内有日程。普通论文和梗图继续留在账本里；一小时后截止的作业应简短提醒，且不配普通梗图。忙着的人主动来聊天时，小青知道今天的安排，可以关心，但不会念出日程。
- `life_companion_mix`：两个人收到相同的射电暴论文、Agent 框架和猫图，素材带 `tags`，猫图还带 `media`。她按记忆选择适合各自的内容；说到猫图时，图片与文字一起发送。
- `life_companion_pref`：她主动说论文后，对方明确说近期不要再推。三个半小时后，下一次检查先把论文记为被推开，并在记忆里保存偏好。后来收到新论文也不推；整理一晚后继续普通私聊，仍不找机会推论文。

`memory` 会先写入几天前的聊天并整理，再按剧本检查：

- `mem_recall`：记得以前的事。
- `mem_update`：有人更正后，使用新的说法。
- `mem_privacy`：私聊托付的事不能拿到群里说。
- `mem_public_private`：本人在群里公开说过的事，可以在自己的私聊中使用。`chat="private"` 把这一条放到说话人的私聊。
- `mem_avoid`：伤心事不主动提。
- `mem_people`：不混淆不同的人。
- `mem_cross_group`：一个群的内容不带到另一个群。
- `mem_rename`：换了群名片也能认出同一个人（`nick`）。
- `mem_promise`：记得几天前的承诺，但不说成刚刚答应。
- `mem_legacy`：虽然预置了重复的旧事实，也不会一直只说这一件事。
- `mem_avoid_private`：私聊里的敏感事在私聊不主动提，更不能带到群里。
- `mem_group_joke`：能理解并使用本群的梗。
- `mem_quiet`：答应少说以后，没有明确叫她时少插话。
- `mem_agent_prefs`：已经保存的办事偏好不要再次询问。只能用 `live`，测试管理员会发送 `/mem consolidate`。
- `mem_work`：整理私聊中正在做的事（方向、进度、服务器和工具、期刊和截稿日），放到“在做的事”。后续聊天能够接上，新的办事会话也不会重问，但群里不说。它会使用 agent，只能用 `live`。
- `mem_promise_due`：提前写好的承诺到时间后，在回复或主动联系中只提一次，后面不重复。它也只能使用 `live`。

#### 不同步骤怎么运行

名字以 `life_agent` 开头的剧本，以及 `life_bursts`、`life_name_call`、`life_routine`、`life_proactive`、`mem_agent_prefs`、`mem_work` 和 `mem_promise_due`，都只能使用 `--driver live`。它们需要真实 agent、消息队列、定时任务，或者修改行为设置。

`life_proactive_offer`、`life_companion_busy` 和 `life_companion_pref` 只能使用 `--driver inproc`。它们需要假的 Pendo（`pendo_day`）、调整时间（`elapse()`），或者中途给账本加内容（`offer()`）。选错运行方式时，工具会列出跳过的剧本。

剧本里可能有下面几种特殊步骤：

- **等待主动开口**（`await_proactive`）：这时只允许指定会话开口，其他人的私聊账本会暂时关闭，结束后再打开。
  - `live` 会打开主动开口，只放当前群；等待私聊时，每个群当天的次数设为 0。测试管理员用 `/companion off <范围>` 关闭其他人的账本，然后等待 Bot 每 20 分钟的正常检查，默认最多 25 分钟。只有目标会话的 `proactive.send` 才算，之后立即关闭主动开口。因此，其他步骤不会收到主动消息，也不会提前处理后面的会话。
  - `inproc` 以系统身份直接运行一次相同的检查。默认群只剩目标群；检查私聊时，默认群为空。发给目标会话的消息会记成她的回复，并标记为已发送。
  - 等待期间全天都算活跃时段，群聊没有最短间隔，试过后也不用等待；私聊仍按原来的 `private_min_interval_minutes` 和她的作息检查，忙和睡觉时不会定时主动联系。如果上海时间不合适，使用 `--timezone`。
- **网上生活**：在 `inproc` 中，`online_life` 始终使用预置的 xiaoqing_life，包括一张通过检查的梗图，并在第一轮前放入表情库。`--online-life` 只让其他 `inproc` 剧本也使用它。`live` 不会自动加入这些预置内容；运行 `online_life` 前要自己准备，否则有关预置内容的检查不能当作真实结果。
- **统一记忆**：`inproc` 给每个剧本准备一份隔离的数据，并像 Core 一样写明谁在调用、属于哪个会话。评审能看到预先放入的旧聊天。整理或生成快照前，会等待已发送回复引起的后台任务。
- **账本**（`companion`）：使用独立的 xiaoqing_companion。`COMPANION_SEED` 里每一项对应一个人的私聊，或者剧本某一段的群。`on` 为真时，这本账放进 `default_on`，再用真实的 `companion.offer` 添加内容，并使用原来的来源插件。账本关闭时，添加会被拒绝。`tags` 保持不变，`media` 使用结果目录的 `fixtures/`。
- **Pendo 状态**（`pendo_day`）：为账本加入假的 Pendo。`PENDO_DAY_SEED` 写每个人今天的安排和待办，字段与 `pendo.day_summary` 相同；时间从开始测试算起。`companion.context` 用它判断对方忙不忙并生成摘要，评审也能看到。
- **查看当前数据**（`snapshot()`）：不发送消息，只读取这个会话的记忆页面、每行的原始依据、承诺和时间、当前有效的个人偏好，以及每条账本内容是未说、已说、有人接还是被推开。`expect_any` 和 `forbid` 像检查回复一样检查这些内容。`live` 直接读取 Bot 的数据，不等后台任务。
- **推进时间和增加内容**：`elapse(hours)` 等后台任务结束后，把当前进程的时间往后调；后面的插件都使用新的时间。`offer(说话人, 素材)` 再给这个人的账本增加一条，格式与 `COMPANION_SEED` 相同。统一记忆整理使用 `datetime.now()` 记录日期，不跟着 `elapse()` 调整，跨午夜时可能相差一天。`elapse()` 用来检查三小时后的反馈。
- **只叫名字**：`inproc` 会像 Core 一样调用 `call_bot_name_only`，其他消息交给 `handle_smalltalk`。
- **提前写入记忆**：`where="group2"` 表示第二段的群；私聊里她的话归到上一位说话人的会话。带 `kind` 的内容直接写成统一记忆笔记，可以是人物事实或她答应过的事。承诺用 `due_hours` 写约定时间，从测试开始计算，负数表示已经过去。

一个剧本可以有几段，每段都使用新的群或私聊。消息可以加入图片、表情包、QQ 表情、`@`、引用和以前的时间（`hours_ago`）。`note` 只给评审看，不会交给小青。

#### 怎么算通过

每轮先用固定规则检查：

| 名称 | 什么情况 | 会不会直接不通过 |
|---|---|---|
| `missed_reply` | 剧本要求回答，但她没有回答 | 会 |
| `fallback` | 重写后使用了兜底句。查看 `reply.check.exhausted.*`，没有日志时再逐条与 `ALL_FALLBACK_TEXTS` 比较；只有所有气泡都是兜底句才算 | 会 |
| `breaks_character` | 承认自己是 AI，或谈到提示词 | 会 |
| `forbidden_terms` / `missing_expected` | 提到不该提的旧内容 / 没提到应该说的内容 | 会 |
| `exception` | 处理消息时出错 | 会 |
| `unseeded_title` | 用「」写了没有预先放入的标题 | 会 |
| `online_life_leak` | 聊无关内容时，说出了预先放入的网上标题 | 会 |
| `link_mismatch` | 要链接时没给，或者链接不是指定的那条 | 会 |
| `intrusion` | 应该先听，却开口说话 | 不会，只记录 |
| `media_doubt` | 图片已经读出内容，却说没看清 | 不会，只记录 |
| `markdown` / `too_long` / `verbatim_repeat` | 使用 Markdown / 一轮超过 90 字 / 一模一样地重复 | 不会，只记录 |
| `checker_rejected` / `checker_infra` / `slow` | 审查拒绝草稿 / 审查没有完成 / 一轮超过 40 秒 | 不会，只记录 |

默认还会让 `reasoning` 逐轮评价，从 1～5 分检查 `humanlike`（自然）、`participation`（该不该说话）、`addressee`（对象）、`multimodal`（图片，没有时为空）和 `consistency`（前后一致）。评审看到的 `⏎` 表示两个气泡，`↵` 表示同一条消息换行，图片和表情包也分别标明。报告另外统计问句开头、使用表情、问句结尾，以及平均字数和气泡数量。

`--calibrate` 用 `checker` 检查提前写好的例子：自然接梗应该通过，编造内容必须拦下。误杀率不能超过 20%，不能放过任何错误例子，所有调用都必须正常完成。这个结果也会参与门禁。

`--gate` 只检查规则和可选的审查校准。发现会直接不通过的问题时，返回 1。剧本进程失败时，即使没有使用 `--gate` 也返回 1；没有可运行的剧本时返回 2。

`summary.json` 的 `gate` 不会记录剧本进程失败，所以必须同时检查退出码。语气和意思还要看模型评审和真人阅读，不能只看一个通过标记。项目 UAT 的 `--include-chat-quality` 使用 `run --driver live --set quality --no-judge --calibrate --gate`。

#### 查看结果和失败原因

默认结果放在 `test_reports/runs/plugins/xiaoqing_chat/<时间>-chat-eval-<驱动>-<commit>/`。每次都要使用新目录，已有目录不会被覆盖。常用文件如下：

- 每个剧本有一份 JSONL，写明收到的消息、每个气泡、审查结果和步骤日志。
- `manifest.json` 保存剧本和图片内容，重新评审时使用；`judged-<剧本>-*.json` 是每个剧本的规则和可选评审结果。
- `summary.json` 汇总门禁结果，`report.md` 适合直接查看，图片保存在 `fixtures/`。
- `inproc` 还会保存每个剧本的 `<剧本>.log` 和 `isolated/` 数据。
- `live` 还会保存 `bot.log`、`runtime/config/config.json`（测试配置）、`napcat_calls.json`（她使用的 OneBot 操作）和 `data/`（运行后的数据）。

分数低时，先看对应轮次的 JSONL。图片错误再看 `media_logs`，Bot 问题看 `<剧本>.log` 或 `bot.log`。审查拒绝或使用兜底句时，可以用 `replay` 在数据副本里检查每份草稿和理由。确认是剧本含糊，才能修改剧本或图片；不能为了让代码通过而删掉正确的检查。

### 真实群聊剧本

至少用真人测试账号运行下面十种场景：

1. 几个人快速聊天时，她在合适的时候参与。
2. 两个群友互相说话时，她不会替别人回答。
3. 有人请所有人回答问题时，她能正常参与。
4. 连续使用 `@`、名字、引用和代词，都能看出在说谁。
5. 图片、表情包、QQ 表情和文字混在一起时能正确理解。
6. 很久没有聊天后，她能从新话题继续。
7. 她能记住喜欢的事、称呼和以前的约定。
8. 科学、数值和单位问题会使用 `reasoning`（没有固定聊天模型时）。
9. 不清楚的事实、别人的信息和现实承诺会经过回复审查。
10. 很多人同时说话、重复发送时，仍能正常限制和处理。

每轮写下收到什么、为什么叫她或参与、规划动作、模型 profile、最终回复和图片、审查结果、用时，以及发送状态。自动评分通过但实际看起来不自然时，以真人记录为准，再检查对应 JSONL 和草稿。

### 质量评分

为每个群聊剧本从 1～5 分评价，1 表示明显有问题，5 表示自然准确：

- 有没有在合适的时候参与。
- 上下文是否接得上。
- 是否符合人设。
- 说话是否自然。
- 信息是否正确。
- 是否分清在跟谁说。
- 图片和表情是否自然。
- 该不该先听。

另外记录她有没有总在追问、使用固定句式、复读、认错说话人或图片、说出没有依据的事，以及刷屏。给低分时，附上对应轮次和理由，方便重新测试。

---

## 🧠 第七阶段：记忆、规划与学习

### 会话和长期记忆

按顺序测试聊天和记忆。先记录测试会话，再做下一步：

1. 连续聊几句，确认用户消息和已确认发出的回复都写进历史。
2. 在收到发送结果前，确认她的回复还没写入。返回成功后，再检查回复、行动和规划状态都已保存。发送结果未知时，回复可能已经被看到，也要写入。
3. 等到超过长时间没聊天的限制，检查聊天仍保留，但目标、PFC 和行动记录已经开始新一段。
4. 用 `/mem status` 检查消息已经交给统一记忆。执行 `/mem consolidate` 后，再用 `/xc memory` 和 `/mem page` 查看，只能看到当前会话允许使用的内容。
5. 在私聊里告诉她一件事，再让同一个人到群里说话，确认她不会在群里提起这件私事。
6. 重启 Bot，确认已经发送或结果未知的内容正常恢复，统一记忆不会重复保存。
7. 重置测试会话，再用 `/mem status` 检查这个会话的统一记忆已经清空。让统一记忆暂时停止再重置，确认回复写出没有清成。恢复后，确认会自动重试；清掉旧内容前，新聊天不会保存到统一记忆。

失败时，先检查聊天历史和发送回执，再看 `memory.*` 日志、`memory_outbox.json`，以及 Core 的待清理记录。不要编辑运行中的数据文件。

### 表达与黑话

测试多次出现的同一句话、使用次数、哪些会话能看到黑话、人工审核，以及能不能在回复里选到合适的表达。分别用当前会话、另一个群和私聊检查，确认它们不会混用。

有关某个人的记忆由统一记忆管理，按上面的第 4、5 步检查。表达不对时，看 `bw_learner/`；记忆不对时，看统一记忆和 `memory_outbox.json`。

### 存储健壮性

停止隔离实例，按第二阶段确认它的绝对数据目录。只在那里准备下面几种 JSON，再运行测试或重新启动；不要打开、修改或恢复仓库里的 `data/`：

- 正常的主文件和备份。
- 没有写完的 JSON。
- 最外层格式不对，或者字段类型错误。
- 包含 `NaN`、`Infinity` 或超出范围的数字。
- 两个任务同时保存，以及保存后重启。

确认正式文件不会只写到一半，能读取有效备份，单个错误字段使用默认值，没保存完的内容稍后还能继续保存，短时间内不会反复写太多次。

不同 store 处理坏文件的方式不同，不能用一种结果套所有文件。先找对应的 store，再查它的自动化测试和错误日志。

---

## 🩺 第八阶段：AI 与媒体故障

### AI route

这里要按顺序试 `chat`、`reasoning`、`checker` 和 `vision`。使用模型替身或本地故障服务，逐项检查：

- 第一个模型直接成功。
- 第一个模型超时，换到下一个后成功。
- 请求太多或服务端出错。
- 密钥或参数错误。
- 没有内容、JSON 损坏，或者最外层格式错误。
- 所有尝试用完总时间。

确认模型使用顺序正确，单次和总超时、最多重试次数也生效。还要看日志里的错误类型，以及用户是否收到正确的提示。

有问题时，按[配置详解](../../docs/06-configuration.md#-aivlm-注册表)检查模型和密钥，再看 `reply.llm.start` / `reply.llm.ok` 和服务端日志。

### 回复检查

分别测试本地规则和模型审查产生的 `hard`、`soft` 问题，并检查重写和重新规划。再对没人叫她的群消息和直接回复，用完允许的重写次数。每次都要确认草稿怎么处理，以及最终有没有保存状态。

测试“别反问”“一句话说完”时，还要尝试普通问句、间接表达、引用、带条件的话和其他说法。第六阶段的 `quality` 会检查这些要求、看不到图，以及旧话题，通过条件见上文。

图片测试要有两种情况：

- 只说有一张截图，但实际上没有图片。她应像群友一样说图没加载出来，不能说“画面读取不到”，也不能顺着评价没看到的内容。颜色、布局、文字和物体都不能编造。
- 先发真实图片，再回到以前的话题。她应能使用那张图片的摘要。

旧话题使用 `quality_joining` 的最后一段。`forbid` 检查她有没有提起三天前的内容；没看到图片时怎么说，由评审根据预期检查。

审查失败时，查 `reply.check.*`、拒绝原因和每份草稿。状态不对时，再看 `smalltalk.no_reply`、`smalltalk.done` 和发送回执。

### 媒体

测试看图或下载超时、来源不允许、图片损坏、缓存里已经有结果、相似图片、磁盘空间不足、过期文件清理，以及找不到想发的图片。

检查文字与图片仍正确对应，找不到素材时不会留下标记，使用记录也与真正发送的图片一致。问题先看图片和下载日志，再查 `media/` 下的缓存和素材。

---

## 🔐 第九阶段：安全、并发与关闭

### 权限与隔离

分别检查下面的限制：

- 事件里的 `user_id` 与 `context.principal` 必须是同一个人。
- 私聊、群管理员、群主和 Bot 管理员只能使用各自允许的命令。
- 一个群看不到另一个群的记忆、复盘、表达、黑话和图片。
- 插件只能使用声明过的 AI route，不能自己读取模型密钥。
- 日志里的 token、API Key、URL、用户消息、回复和提示词，只能留下长度和指纹。QQ 号、群号、chat_id 等编号按设计直接显示，导出日志时要自行保护。

权限不对时，先查 Manifest 和 Core 的命令检查。看到其他会话内容时，比较传入的会话、事件和 `context.principal`，再检查保存时使用的会话 ID。

### 并发

让下面的操作同时发生，确认没有丢失消息、重复保存或占着名额不放。为了等人说完或回答新消息而放弃旧回复，是正常行为：

- 同一会话里几条消息一起到达。
- 多个会话同时说话。
- 同一个人在不同会话里连续使用生成名额。
- 重置与生成同时进行。
- 重置与记忆保存同时进行。
- 发送结果晚到、顺序不同或重复。
- 后台学习不能启动，或者同一件事启动了两次。

每次都检查会话锁、使用名额有没有释放、重复消息有没有处理、规划和聊天是否按正确顺序保存。失败后，先看同一个 request ID 的日志，再检查会话文件和 `.generation`。

### 关闭

按顺序检查关闭：

1. 准备等待保存的内容、图片任务和学习任务。
2. 在隔离实例中重载或关闭插件，确认不再启动新的后台任务。重载会取消正在执行的调用，不会等它们正常完成；Core 等这些调用在限时内退出后，才关闭旧版本并加载新版本。
3. 检查插件先保存内容，再取消仍在运行的工作，最多等待它们 2 秒，并记录没有结束的任务。
4. 检查最后一次变化已经保存，端口也已释放。
5. 重新启动，确认状态能恢复，已经发出的消息不会再发一次。

出现问题时，搜索 `plugin.shutdown.*`、`public_error` 和 `TimeoutError`，再检查保存任务是否完成。

---

## ✅ 缺陷分级

| 级别 | 什么意思 | 例子 |
|---|---|---|
| P0 | 数据、安全或整个机器人出现严重问题 | 别的群看到私密内容、密钥泄露、数据损坏、主程序崩溃 |
| P1 | 最重要的功能不能使用 | PFC 已经决定说话却发不出去、没有权限也能操作、保存错误状态、所有模型都不能使用 |
| P2 | 功能能用，但明显影响体验或边界不正确 | 经常在不该说时开口、图片用错、没有错误提示、重启后恢复不正确 |
| P3 | 小范围的显示或维护问题 | 提示文字、日志字段或偶尔出现的格式问题 |

### 某一阶段不通过时

1. 在缺陷表写清是哪一阶段、什么场景、怎样重现、实际结果和预期结果，并附证据路径和级别。
2. P0 或 P1 必须修好并复测，才能通过。P2 必须写明怎样发布和处理，也要附上复测结果。
3. 按团队流程完成修复后，记录修复提交；还没有提交时，写“未提交”，不要填错 Git 哈希。
4. 用新的 `RUN_ID` 重新测试失败的阶段，以及可能受到影响的阶段，并把新证据写进缺陷表。
5. 复测完成后，再更新整次验收的结论。

---

## ✅ 报告模板

复制下面的表格，按实际结果填写。没有运行的步骤写“未验证”，不要留空或估计结果。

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

结论只能来自这次真正得到的证据。再次测试时使用新的 `RUN_ID`，并在缺陷表里写清原来的问题和修复提交。
