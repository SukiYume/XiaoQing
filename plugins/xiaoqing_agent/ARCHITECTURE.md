# XiaoQing Agent 架构

`xiaoqing_agent` 在插件层替发起人办事：聊天插件把明确叫小青的话交过来，它先判断是不是要办事，再让执行模型调用工具，把结果交回聊天或主动发出。本文写给要读或修改代码的人，说明模块分工、当轮回复和后台任务怎么衔接、长任务的上下文怎么压缩、办事会话怎么存、后台进程怎么回收，以及待批准项怎么核对。配置、命令、权限、工具、数据文件和日志见 [README](README.md)。

文中路径除非写全，都相对 `plugins/xiaoqing_agent/`。

---

## 模块结构

```mermaid
flowchart TD
    CHAT["xiaoqing_chat"] -->|"handle_turn\nreport_delivery\nschedules"| MAIN["main.py"]
    SCH["Core 调度器"] -->|"run_schedule"| MAIN
    COMP["xiaoqing_companion"] -->|"overview / summary\ndecide_approval\ncancel_schedule"| MAIN
    MAIN --> TRI["triage.py\n(判断)"]
    MAIN --> RT["runtime.py\n名额 / 交付 / 关闭"]
    RT --> LOOP["loop.py\n模型与工具循环"]
    RT --> MEM["memory.py\nmemory.recall / record"]
    RT --> SK["skills.py\n技能索引"]
    RT -->|"companion.offer"| COMP
    LOOP --> TOOLS["tools.py"]
    TOOLS --> CR["command_runner\nCore 命令执行"]
    TOOLS --> LT["local_tools\nprocesses.py / process_tree"]
    TOOLS --> SSH["qingssh\nagent_command"]
    TOOLS --> CDX["codex\nagent_task"]
    TOOLS --> HIS["chat.history"]
    LOOP --> STATE["delivery / receipts\ntasks / sessions"]
```

| 模块 | 职责 |
|---|---|
| `main.py` | 插件入口和 `/agent` 命令。提供的服务见 [README 的服务和能力](README.md#服务和能力)（`agent.handle_turn` 把判断和执行分两步，判断时聊天侧可同时生成回复）；另有重置范围时的 `forget` 和换主账号时的 `migrate_owner` |
| `triage.py` | 用 `triage` 路由判断这句话是闲聊、新任务、问进度、停止还是补充要求；另一次调用只按发起人的原话读出他对待批准项的回答，并逐条核对 |
| `prompts.py` | 从同目录的 `agent.md` 读取判断、执行、批准和自述四段规则，加入当前人设、环境、技能索引和上下文；填好自述里的路径；生成判断和执行共用的功能总表（`capability_summary`，每个顶层入口一行，只取说明的第一句），用不了的入口标“（你用不了）”或“（群管理员才能用）” |
| `runtime.py` | 登记任务和名额（管理员、其他人分开），在后台执行，当轮回复或主动发结果（主动发出的话先经 `chat.finish_text` 收尾），记录送达情况，补发结果，停止任务和关闭时收尾；本机路径（运行环境、产出目录、自述和技能索引）只写进 Core 签发了 `local_tools` 的任务；执行过参数带凭据的命令时在写记录前隐去参数值；换主账号时合并数据 |
| `loop.py` | 执行循环：模型选工具，程序执行；处理运行中的补充要求、步数和时间上限，把过长的上下文压成进度摘要，从上下文超限和输出截断里恢复，并记录完整过程 |
| `tools.py` | 定义和执行工具。工具表按发起人能力生成，本机工具每次调用前向 Core 复核；命令输出超过上限时，`_preview` 截出头尾交给模型，全文存进工作目录的 `.xiaoqing/outputs/` |
| `processes.py` | 一个任务的后台进程：启动、把输出写进日志、整棵进程树回收，见[后台进程](#后台进程) |
| `skills.py` | 扫描自有和共用的技能目录，读出每份 `SKILL.md` 的 frontmatter，排成系统提示里的索引 |
| `shells.py` | 选出跑命令用的 shell（按配置，或 Windows 优先 Git Bash、退回 PowerShell）。命令执行、进程树回收和输出上限使用 Core 的 `core.shared.process_tree`，和 `/shell` 是同一套 |
| `delivery.py` | 将文字与图片合并发送，语音、视频单独发送，其他文件上传。逐项结算附件回执，返回整次交付的送达状态 |
| `receipts.py` | 保存命令带回的发送回执，根据附件的实际发送结果提交；没发出或任务结束时释放占用 |
| `tasks.py` | 任务数据、聊天会话与发起人身份，以及按会话保存的任务记录和执行记录 |
| `sessions.py` | 保存每位发起人在每个会话里的连续办事消息；隔久了从头开始，轮数超限时从最早一轮开始丢；撤回最近几轮，记住固定的模型；一轮结束时补齐消息结构，压缩过的一轮接替更早各轮的消息，见[办事会话文件](#办事会话文件) |
| `memory.py` | 开新会话时从统一记忆取得发起人的记忆并给取到的笔记记一次使用，办完后写一条办事经过；让记忆隐去一个会话里的凭据 |
| `schedules.py` | 定时任务的四个工具，私聊和群里都能用；把时间和重复方式转换成 Core 日程表的触发方式，并写出每条的一行说明 |
| `approvals.py` | 保存没人在场时的待批准项和免问清单；判断哪些调用能直接执行、每条能免掉什么，记下和取走待批准项，生成发给发起人的说明 |
| `config.py` | 读取 `config.plugins.xiaoqing_agent`；数值超出范围时取最近的边界，字段类型错误时使用默认值 |

聊天侧的交接在 `plugins/xiaoqing_chat/agent_bridge.py`。Core 侧的能力签发在 `core/app/plugin_context.py`，命令执行器在 `core/runtime/dispatcher.py` 的 `run_command_text`，命令权限和发起人直接发命令时一样，由 `core.sdk.router.command_access` 判断。

---

## 当轮回复和后台任务

`main._start_and_wait` 是聊天交来的任务和 `/agent run` 共用的入口：

1. `AgentRuntime.start` 先用 `_admission` 按身份数名额。不能启动时返回一句原因（说法见 README 的[会话与群聊](README.md#会话与群聊)），直接作为这一轮的回复。
2. 能启动就登记任务，在后台运行 `loop.run_agent_loop`。
3. `AgentRuntime.wait_inline` 最多等 `inline_wait_seconds`，等待期间 `task.inline_waiter` 不为空。这段时间里 `tools._send_message` 不发不带文件的进度，回报让模型做完再一次交付。
4. 执行模型每次在调用工具的同一条消息里说了话，`run_agent_loop` 就把这句存进 `task.preface`。
5. 等到了结果，`inline_reply` 把它作为这一轮的回复交给聊天。没等到时，这一轮回复 `task.preface`，没有就回空；任务转为后台，之后由 `runtime` 主动发送最终结果。任务结束时先保存任务记录、会话和办事记忆，再把结果交给等待方，等待在这段时间里到点也算没等到。

她说给对方的话有三路出口，收尾是同一套（聊天侧的 `agent_bridge.finish_agent_text`，它调用聊天回复的 `reply_generator.finish_reply_text`）：当轮回复由聊天侧在发出前收尾；后台任务的结果和定时任务的回报经 `AgentRuntime._deliver`、进度消息经 `_send_progress`、定时任务到点却没有名额时的那句经 `runtime.tell`，发出前都调用 `runtime._finished`（`chat.finish_text` 服务，服务不在时原样发）。待批准项的消息由 `approvals.approval_requests` 生成后直接发出，不经过收尾。`inline_reply` 交出当轮回复前先用 `_finished` 试一遍：整句经收尾后不剩字时（比如只写了一个发不了的表情标记），在前面补上 `delivery.NOTHING_TO_ADD`，也就是结果里没有话要交代时说的那一句，这一轮不会没有回复。

聊天里问进度（分流结果 `status`）走 `AgentRuntime.spoken_status`，一件事一句；`/agent status` 走 `status_text`，带任务 ID 和计划。

`tools._run_xiaoqing_command` 执行到清单里声明了 `secret_args` 的命令时，用 `tools.secret_values` 取出凭据记进 `ToolEnv.secrets`：第 `secret_args` 个参数起到行尾的原文，外面包着一对引号时再加引号里面的，每一份另带它在 JSON 字符串里的转义写法（工具调用的参数是 JSON 文本），不到 `core.shared.text.MIN_REDACT_CHARS` 个字符的不算。任务结束时 `AgentRuntime._redact_turn` 先把这些值从本轮原话、补充、往返消息（执行记录和要存进会话的上下文，后者压缩过时带着进度摘要）和回复里换成 `〔已隐去〕`（`core.shared.text.redact`），再隐去这个会话里已经存下的同样的值：更早的任务记录和执行记录（`TaskStore.redact`）、聊天记录（`chat.redact`）和统一记忆（`memory.redact_scope`）；办事会话在 `SessionStore.append` 追加这一轮时连同前几轮一起隐去。哪一处没隐掉，`_redact_turn` 在回复后面补一句告诉发起人。之后才写任务记录、执行记录和办事经过。没人在场时这类命令不执行，也不记成待批准项。

`agent.md` 的“回复”一节要求模型动手时在调用工具的那条消息里说一句去做什么，第 4 步取的就是这句。`_start_and_wait` 返回当轮等到的结局：`_act` 把它作为 `status` 交回聊天，`/agent run` 按它定命令结局；转到后台的任务是空串，所以聊天侧不会把这句当成待回答的问题收回。`inline_reply` 把任务登记进 `_awaiting_report`，`report_delivery` 只认这里的任务；转到后台的任务不在其中，那句顺带的话的发送结果不改任务记录。

---

## 上下文压缩与恢复

长任务里，执行循环要让发给模型的上下文不超过模型的窗口，又不能让模型忘掉前面做过什么。`runtime._run` 为此准备两份消息列表，里面是同一批消息对象：

- `messages` 是发给模型的上下文，开头是系统提示，末尾是本轮请求。
- `transcript` 是完整记录。循环新加的每条消息两边都追加，压缩只替换 `messages` 里的元素，不改消息对象，所以执行记录始终是原文。`TaskStore.save_transcript` 写盘时用 `core.sdk.ai.without_reasoning_ciphertext` 去掉推理项的密文。

每次调用模型都经过 `loop._complete_step`：

1. `messages` 的总字符数超过 `context_chars` 时调用 `_compact`。字符数由 `_message_size` 逐条计算，正文、`reasoning_content` 和工具调用参数都算，加密推理项的密文不算：它每个推理 token 占一百多个字符，算进去会让上下文过早被压缩。系统提示和本轮请求压不掉，扣掉它们以后的额度留给对话，保留其中最近四分之一的原文。
2. `_split_point` 从末尾往前数出要保留的尾部。切分点只落在发起人或模型的消息上，一次调用和它的全部工具回报要么都留下，要么都移出。
3. `_compact` 把移出的那一段压成纯文本记录（不带执行系统提示、推理内容和附图，过长的工具参数与回报只留头尾），用专门的摘要系统提示做一次不带工具的模型调用写成进度摘要；那一段里已有更早的摘要时，一并交给模型更新。摘要作为一条发起人一侧的消息放回原位。本轮请求始终留在上下文里，附图也按这个对象找它；它落在移出的那一段时排在摘要前面，摘要里它之后的进展和补充要求不会跑到它前头。
4. 摘要调用失败或返回为空时，摘要的位置只放那一段里发起人一侧的消息，按先后列出，本轮请求的位置上是一句指向它原文的话，任务继续。
5. 压缩后 `ToolEnv.selected_plugins` 回到 `system_plugins`，也就是命令说明写在系统提示里的服务。任务中途用 `xiaoqing_commands` 查到或第一次写入时拿到的说明已经随那一段移出，这些服务再写入时由 `tools._contract_first` 重新给说明。
6. 接口报 `request_too_large` 时，保留的原文减半后再压缩并重试，一次调用最多恢复 `_MAX_OVERFLOW_RECOVERIES` 次。Core 把 413 和正文说上下文超长的 400 都归为这一类，见[配置说明的错误类别](../../docs/06-configuration.md#provider-secret)。

保留下来的模型消息带着原有的推理，思考模式的接口在请求带工具时要求历史里每一轮的推理都带回。`loop._assistant_message` 留下两种：DeepSeek 的 `reasoning_content`，只要是字符串就留，空串也留；OpenAI Responses 接口的加密推理项，在 `core.sdk.ai.REASONING_ITEMS` 这个键里。更早的推理只随被移出的那一段离开上下文。

`agent` route 中途换模型时，循环不改消息，差异由 Core 在发请求时处理：推理项只带回给产生它的上游模型，发往 Chat Completions 的请求里没有这个键；这类请求带工具，并且目标模型开了思考或历史里已有 `reasoning_content` 时，缺少 `reasoning_content` 的工具调用消息补一个空串。加密的推理项只在产生它的这一轮里有用，`sessions.settle_turn` 把一轮存进会话前去掉它。

`finish_reason` 是 `length` 时，`run_agent_loop` 不执行这一步的工具调用。调用留在上下文里，参数换成合法 JSON（写到的长度和开头一小段），各配一条回报说明没有执行、写到第几字被截断，模型据此把内容拆短；执行记录里留的是模型的原始输出。只有正文时，正文不当作交付，另追加一条提示。连续超过 `_MAX_TRUNCATED_REPLIES` 次就以 `failed` 结束。

压缩过的任务结束时（`ToolEnv.compacted`），`_run` 把整段 `messages`（进度摘要、本轮请求和留下的原文）作为这一轮存进会话，`SessionStore.append` 把任务开始时已有各轮的消息清空，只留它们的原话、补充、回复和服务名。下一轮从摘要接着做，不用重新压缩。没压缩过的任务只存本轮新增的消息。

`loop.complete` 把每次模型调用限制在任务剩下的时间里（`ToolEnv.remaining`）：`agent` route 自己的重试和总时限可能更长，到任务的时限还没回来就按调用失败处理。时间用完后的收尾调用从开始算起另有 `WRAP_UP_SECONDS`，`runtime._run` 的硬超时比它再晚 30 秒。

模型调用失败时循环正常返回一个 `failed` 的结局，`_run` 照常经 `settle_turn` 把这一轮存进会话：没有回报的调用补上“没有结果”，失败回复补成一条模型消息。所以发起人说“继续”时，下一个任务能看到停在哪一步。

---

## 办事会话文件

`SessionStore` 给每个（会话, 发起人）存一份 JSON：`session_id`、`revision`、`updated_at`、`system`、`memory`、`model` 和各轮 `turns`，读改写都持有路径锁。会话用过的服务由 `Session.plugins` 从留着的各轮推出，不单独存。

- **接上或新开**：`load` 只给出还能接着用的会话，也就是有轮次或固定了模型，并且 `updated_at` 距今不到 `session_idle_minutes`。`runtime._prepare` 只给还没有轮次的会话取记忆和最近任务摘要；已经有轮次的会话，近期聊天只带上一轮结束以后的。
- **写回**：任务结束时，`append` 在两种情况下追加这一轮：文件里还是同一个 `session_id`，或者文件的 `revision` 和任务开始时一样。追加、撤回和清空都让 `revision` 加一。`/agent new` 写入一个 `revision` 更大的“已清空”标记，清空前就在跑的任务因此不会把旧会话写回来。
- **固定模型**：`pin_model` 改 `model`，把 `updated_at` 记成现在，不加 `revision`。快过期的会话因此从这一刻重新计算过期，上一轮结束到这一刻之间的聊天也不再当作近期聊天带上。新会话的第一件事还在跑时，文件里没有它的会话，固定的模型先存成一份没有轮次的会话，那件事结束时照样接得上。`append` 以文件里的 `model` 为准，任务进行中换的模型留得住；文件的 `updated_at` 比任务开始时读到的还早，说明那是过期的旧会话，它的模型不沿用。`_prepare` 只在 Bot 管理员的任务里把它放进 `ToolEnv.pinned_model`，`loop.complete` 每次调用模型都带上，压缩摘要和收尾也在内。
- **撤回**：`undo` 从最后一轮往前删。留下的轮次一条消息都没有时，说明它们的消息已经并进撤掉的那一轮的进度摘要，就一并删掉。`updated_at` 记成撤回的时刻，还留着轮次时，撤掉的那几轮在聊天里的往来不再当作近期聊天带上；撤空时下一件事按新会话开始，近期聊天和最近任务摘要照常带上。

---

## 后台进程

`process` 工具的进程由 `ToolEnv.processes`（`ProcessTable`）管理，一个任务一份：

1. `ProcessTable.start` 先打开日志文件，打不开时抛出 `OSError`，命令不启动。再用 `core.shared.process_tree.start_process` 启动命令，stderr 并进 stdout，登记成 `BackgroundProcess`。这几步包在 `await_owned` 里，中途取消时也先登记好，之后一定回收得到。
2. 每个 `BackgroundProcess` 有两个协程。`_watch` 等命令退出，随即终止它留下的整棵进程树，再记下时刻：`running` 为假时树里已经没有进程在跑，状态和 `MAX_RUNNING` 都按它算。`_record` 把输出读到一块写一块；日志写到 `MAX_LOG_BYTES` 或写入出错时，把原因记进 `failure`，终止整棵进程树，再把余下的输出读完丢掉。`poll` 等的是 `_watch`，命令退出后再等 `_record` 写完管道里剩下的输出。
3. `runtime._run` 在执行循环外面的 `finally` 里调用 `stop_all`，做完、出错、超时、停下、重置会话和关闭都经过这里，先收回进程再收尾和交付。`decide_in_person` 执行同意的调用后也同样回收，启动过后台进程时在结果里写明它已经随这次决定结束。

`run_python` 和 `run_shell` 用的 `run_process` 也建在 `start_process` 返回的 `ProcessTree` 上，两条路用同一套 Windows Job 和 POSIX 进程组回收。

---

## 待批准项

待批准项只属于私聊：记下、回答和执行都按发起人在私聊里的身份。群里排的定时任务到点时，`tools.hold_for_approval` 不记待批准项，只回报这一步要他本人在群里说；免问清单同样只有私聊里排的任务有（`AgentRuntime._with_exemptions` 和 `schedules.cancel_own` 在群里不动它）。

### 读出当面的回答

私聊里有待批准项时，`AgentRuntime._prepare` 在执行前调用 `_answer_pending`：

1. `triage.read_answers` 用 `triage` 路由单独调用一次模型，只给发起人这一轮的原话，以及每条待批准项和墓碑的编号与原样内容。
2. `triage.parse_answers` 核对模型给出的每条 `{id, approve, always, quote}`：`id` 要在这次给出的编号里，并且只出现一次；`approve` 和 `always` 是布尔值，`always` 可以省略；`quote` 忽略空白后要逐字出现在原话里，用的是 `core.shared.text.quote_in`，也是记忆整理核对出处的函数。有一条不符合就整批作废，返回空列表。
3. 核对通过的决定逐条交给 `tools.decide_approval`：取走即作数，同意的按发起人此刻的权限照原样执行存下来的调用，`always` 能免掉什么由这条调用的性质决定。
4. 回报和还在等他的几条由 `approvals.pending_block` 写进这一轮的请求，规定执行模型只交代结果、不能照聊天记录自己再做一遍。

`/agent approve`、`/agent reject` 和“小青”页的按钮走 `AgentRuntime.decide_in_person`：它建一条单独的任务记录（`source` 分别是 `command` 和 `web`），再调用同一个 `tools.decide_approval`。

### 免问清单的键

`write` 命令按命令码免问。`execute` 命令和 `approvals.HELD_TOOLS` 里的工具（`process` 只有 `start` 要问）按 `approvals.call_key` 记一次调用：工具名、一个空格，再加参数的规范 JSON（键排序、不留空白）。命令写成 `call_key("xiaoqing_command", {"command": 命令文本})`。命令码里没有空白，两种键不会撞上。墓碑拦下同一轮里重复的旧调用时，比的也是这个键。

---

## 重置

`forget` 交给 `AgentRuntime.forget_scope`：先停下这个会话里在跑和等发送结果的任务，它们停下后不写任何记录，再删除 [README 定时任务一节](README.md#定时任务)“重置会话时删除的内容”里列出的数据。
