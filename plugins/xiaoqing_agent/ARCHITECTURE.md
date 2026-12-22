# XiaoQing Agent 架构

`xiaoqing_agent` 在插件层替发起人办事：聊天插件把明确叫小青的话交过来，它先判断是不是要办事，再让执行模型调用工具，把结果交回聊天或主动发出。本文写给要读或修改代码的人，说明模块分工、当轮回复和后台任务怎么衔接，以及待批准项怎么核对。配置、命令、权限、工具、数据文件和日志见 [README](README.md)。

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
    RT -->|"companion.offer"| COMP
    LOOP --> TOOLS["tools.py"]
    TOOLS --> CR["command_runner\nCore 命令执行"]
    TOOLS --> LT["local_tools\nprocess_tree"]
    TOOLS --> SSH["qingssh\nagent_command"]
    TOOLS --> CDX["codex\nagent_task"]
    TOOLS --> HIS["chat.history"]
    LOOP --> STATE["delivery / receipts\ntasks / sessions"]
```

| 模块 | 职责 |
|---|---|
| `main.py` | 插件入口和 `/agent` 命令。提供的服务见 [README 的服务和能力](README.md#服务和能力)（`agent.handle_turn` 把判断和执行分两步，判断时聊天侧可同时生成回复）；另有重置范围时的 `forget` 和换主账号时的 `migrate_owner` |
| `triage.py` | 用 `triage` 路由判断这句话是闲聊、新任务、问进度、停止还是补充要求；另一次调用只按发起人的原话读出他对待批准项的回答，并逐条核对 |
| `prompts.py` | 从同目录的 `agent.md` 读取判断、执行、批准和自述四段规则，加入当前人设、环境和上下文；给 Bot 管理员的任务填好自述里的路径；按发起人权限提供命令清单，用不了的入口标“（你用不了）”或“（群管理员才能用）” |
| `runtime.py` | 登记任务和名额（管理员、其他人分开），在后台执行，当轮回复或主动发结果（主动发出的话先经 `chat.finish_text` 收尾），记录送达情况，补发结果，停止任务和关闭时收尾；执行过参数带凭据的命令时在写记录前隐去参数值；换主账号时合并数据 |
| `loop.py` | 执行循环：模型选工具，程序执行；处理运行中的补充要求、步数和时间上限、上下文压缩，并记录完整过程 |
| `tools.py` | 定义和执行工具。工具表按发起人能力生成，本机工具每次调用前向 Core 复核 |
| `shells.py` | 选出跑命令用的 shell（按配置，或 Windows 优先 Git Bash、退回 PowerShell）。命令执行、进程树回收和输出上限使用 Core 的 `core.shared.process_tree`，和 `/shell` 是同一套 |
| `delivery.py` | 将文字与图片合并发送，语音、视频单独发送，其他文件上传。逐项结算附件回执，返回整次交付的送达状态 |
| `receipts.py` | 保存命令带回的发送回执，根据附件的实际发送结果提交；没发出或任务结束时释放占用 |
| `tasks.py` | 任务数据、聊天会话与发起人身份，以及按会话保存的任务记录和执行记录 |
| `sessions.py` | 保存每位发起人在每个会话里的连续办事消息；隔久了从头开始，轮数或字数超限时从最早一轮开始丢；一轮结束时补齐消息结构 |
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

`tools._run_xiaoqing_command` 执行到清单里声明了 `secret_args` 的命令时，用 `tools.secret_values` 取出凭据记进 `ToolEnv.secrets`：第 `secret_args` 个参数起到行尾的原文，外面包着一对引号时再加引号里面的，每一份另带它在 JSON 字符串里的转义写法（工具调用的参数是 JSON 文本），不到 `core.shared.text.MIN_REDACT_CHARS` 个字符的不算。任务结束时 `AgentRuntime._redact_turn` 先把这些值从本轮原话、补充、往返消息和回复里换成 `〔已隐去〕`（`core.shared.text.redact`），再隐去这个会话里已经存下的同样的值：更早的任务记录和执行记录（`TaskStore.redact`）、聊天记录（`chat.redact`）和统一记忆（`memory.redact_scope`）；办事会话在 `SessionStore.append` 追加这一轮时连同前几轮一起隐去。哪一处没隐掉，`_redact_turn` 在回复后面补一句告诉发起人。之后才写任务记录、执行记录和办事经过。没人在场时这类命令不执行，也不记成待批准项。

`agent.md` 的“回复”一节要求模型动手时在调用工具的那条消息里说一句去做什么，第 4 步取的就是这句。`_start_and_wait` 返回当轮等到的结局：`_act` 把它作为 `status` 交回聊天，`/agent run` 按它定命令结局；转到后台的任务是空串，所以聊天侧不会把这句当成待回答的问题收回。`inline_reply` 把任务登记进 `_awaiting_report`，`report_delivery` 只认这里的任务；转到后台的任务不在其中，那句顺带的话的发送结果不改任务记录。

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

`write` 命令按命令码免问。`execute` 命令和 README 表里的五个工具按 `approvals.call_key` 记一次调用：工具名、一个空格，再加参数的规范 JSON（键排序、不留空白）。命令写成 `call_key("xiaoqing_command", {"command": 命令文本})`。命令码里没有空白，两种键不会撞上。墓碑拦下同一轮里重复的旧调用时，比的也是这个键。

---

## 重置

`forget` 交给 `AgentRuntime.forget_scope`：先停下这个会话里在跑和等发送结果的任务，它们停下后不写任何记录，再删除 [README 定时任务一节](README.md#定时任务)“重置会话时删除的内容”里列出的数据。
