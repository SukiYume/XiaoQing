# 🤖 Codex

Bot 管理员可以在 QQ 私聊或群聊里，把编程任务交给 Bot 主机上的 Codex CLI。提交任务后不用一直等，做完后文字和图片会发回原来的聊天。

每项工作可以使用一个会话标签，例如 `research`。每个标签各自保存工作目录、Codex 上下文、任务队列和对话记录。同一标签的任务按顺序执行，后面的任务能接着前面的内容继续。不同标签的任务可以同时执行。

---

## 🔐 使用条件

- 在 Bot 主机上安装 Codex CLI 并登录。运行 Bot 的账户必须能直接运行它。可执行文件默认为 `codex`，在其他位置时，用 `codex_bin` 指定路径。
- 安装 Pillow。它用来检查图片，随 `python -m pip install -e ".[plugins]"` 安装。Manifest（插件的 `plugin.json`）把它列为可选依赖，但缺少 Pillow 时插件无法加载，纯文字任务也不能用。

---

## 🔐 权限与运行边界

> [!WARNING]
> Codex 在 Bot 主机上运行，可能修改文件和执行命令。它能做什么，由 Bot 账户、`sandbox`、`approval_policy` 和工作目录共同决定。`danger-full-access` 会让 CLI 使用 Bot 账户能访问的文件系统权限，只有在你确认这些权限都可以交给任务时才使用。

请为任务准备专用工作目录，把 `allowed_cwd_roots` 限制到需要的范围，并只把 Bot 管理员权限交给可信的人。`allowed_cwd_roots` 只检查任务从哪个目录启动，启动后能访问什么，仍由沙箱和 Bot 账户决定。

`/codex` 在 Manifest 中标记为 `admin_only: true`。只有 `config/secrets.json` 的 `admin_user_ids` 中的用户能使用，私聊和群聊都支持。群里的任务进度和结果全群可见，不要在群里提交敏感信息。插件没有在 QQ 中批准 Codex 操作的步骤，提交任务前请检查 `sandbox` 和 `approval_policy`。

---

## ⌨️ 命令

<!-- manifest-command-aliases:start -->
| 功能 | 推荐入口 | Manifest 等价别名 |
| --- | --- | --- |
| Codex 会话队列 | `/codex` | 仅此入口 |
<!-- manifest-command-aliases:end -->

先创建会话，再提交任务：

```text
/codex create research
/codex research 检查当前测试失败
/codex status research
```

第一条命令会显示 `已创建 Codex 会话 research` 和工作目录名称。第二条会显示任务编号，例如 `research #1`，前面还有任务时也会显示数量。完成后，Bot 会发送以 `[codex:research #1] 完成:` 开头的结果。执行失败、超时或取消时，也会说明结果。第三条可以查看任务是否正在运行、还有多少排队任务，以及 token 和磁盘用量。

| 用法 | 说明 |
| --- | --- |
| `/codex create <name> [cwd:<path>]` | 创建会话，可以指定任务从哪个目录启动 |
| `/codex <name> <任务>` | 向会话提交任务 |
| `/codex list` | 列出会话 |
| `/codex status [name]` | 查看全部或指定会话状态 |
| `/codex cancel <name> [job_id]` | 不写编号时取消当前任务，写编号时取消这个任务，正在运行或排队都可以 |
| `/codex clear <name>` | 清空指定会话的排队任务，正在运行的任务继续执行 |
| `/codex delete <name> [--force] [--protected]` | 删除会话，把历史移到归档目录 |
| `/codex help` | 显示帮助 |

会话名可以用 1～32 个字母、数字、下划线或横线，不能与管理命令同名。

`cwd:` 后面必须是绝对路径，目录要已经存在，并且位于 `allowed_cwd_roots` 内。不写时使用默认工作目录，插件会自动创建。Windows 路径建议用 `/`，例如 `C:/workspace/project`，Linux 和 macOS 使用对应的绝对路径。路径含空格时加引号。

> [!WARNING]
> `/codex delete` 会立即删除会话，并丢弃排队任务，没有二次确认。任务正在运行时，需要 `--force` 才会终止并删除。受保护的会话必须同时使用 `--force --protected`。删除和取消都不会撤销 Codex 已经对文件或其他程序做出的修改。
>
> 归档只能短期保存，不能当作备份。从归档时算起，保留 `artifact_retention_days` 天（默认 30 天），之后会在清理时永久删除。如果之后在归档目录里直接增减文件或子目录，保留时间可能重新计算。需要长期保留历史时，请另行备份。

子命令也可以写成下面的别名：

- `create`：`new`、`创建`。
- `list`：`ls`、`列表`。
- `status`：`状态`。
- `cancel`：`stop`、`取消`、`停止`。
- `clear`：`清空`。
- `delete`：`del`、`remove`、`rm`、`删除`。
- `help`：`帮助`、`?`。

---

## ⚙️ 基础配置

在 `config/config.json` 中配置：

```json
{
  "plugins": {
    "codex": {
      "codex_bin": "codex",
      "default_cwd": "C:/workspace",
      "allowed_cwd_roots": ["C:/workspace"],
      "sandbox": "workspace-write",
      "approval_policy": "never",
      "skip_git_repo_check": true,
      "max_parallel_jobs": 2,
      "per_session_queue_limit": 10,
      "job_timeout_seconds": 3600,
      "arxiv_summary": {
        "label": "astro-ph",
        "cwd": "C:/workspace/arxiv",
        "methodology": "arxiv-summary-methodology.md"
      }
    }
  }
}
```

| 字段 | 规则 |
| --- | --- |
| `default_cwd` | 默认工作目录。省略时使用 `data/codex/workspaces/` |
| `allowed_cwd_roots` | 允许作为任务启动位置的目录及其子目录。省略时只包含默认工作目录 |
| `sandbox` | Codex CLI 的文件系统限制。接受 `read-only`、`workspace-write`、`danger-full-access`，默认 `workspace-write` |
| `approval_policy` | Codex CLI 何时请求批准。接受 `untrusted`、`on-failure`、`on-request`、`never`，默认 `never` |
| `skip_git_repo_check` | 默认 `true`，允许在 Git 仓库外执行任务 |
| `protected_sessions` | 受保护的会话标签，默认为空。列出的会话必须使用 `/codex delete … --force --protected` 才能删除，arXiv 摘要会话会自动加入 |

`codex` 配置也可以写在 `config/secrets.json` 的 `plugins.codex` 下。同一个字段两边都有时，使用 `config/secrets.json` 中的值。字段类型不对或选项不受支持时，使用默认值。其中，`allowed_cwd_roots` 会忽略无效项，没有有效项时只允许默认工作目录。

修改配置后，正在运行的任务继续使用启动时的配置，之后启动的任务使用新配置，包括已经在排队的任务。

---

## 📌 资源预算

下面的设置用来避免任务无限占用时间、内存、磁盘或 QQ 消息。整数小于允许范围时使用最小值，大于允许范围时使用最大值。下面是主要的默认值，字段名以 `_bytes` 结尾时单位是字节：

| 类别 | 字段与默认值 | 作用 |
| --- | --- | --- |
| 队列 | `max_parallel_jobs=2`、`per_session_queue_limit=10`、`emergency_queue_limit=1000` | 同时执行的任务数、每个会话的排队上限，以及防止队列异常增长的上限 |
| 提示 | `max_prompt_chars=200000` | 每个用户任务或插件内部任务最多多少字符 |
| 进程 | `spawn_timeout_seconds=30`、`job_timeout_seconds=3600` | 启动 CLI 和执行一个任务分别最多等待多少秒 |
| 输出 | `max_stdout_bytes=16777216`、`max_stderr_bytes=4194304`、`max_json_line_bytes=1048576` | CLI 的标准输出、标准错误和单条 JSON 消息大小 |
| 结果 | `max_final_output_bytes=8388608`、`max_qq_text_chars=60000` | 最终结果的大小，以及 QQ 最多显示多少字符 |
| 扫描 | `artifact_scan_max_entries=5000`、`artifact_scan_max_depth=8` | 查找图片时最多检查多少个条目、进入多少层目录 |
| 图片 | `max_image_artifacts=20`、`max_image_bytes=20971520`、`max_image_total_bytes=104857600` | 最多处理多少张图片、单张大小和总大小 |
| 解码 | `max_image_pixels=40000000`、`max_image_frames=120`、`max_qq_images=10` | 图片的最大像素数和帧数，以及每次最多发送多少张到 QQ |
| 保留 | `session_ttl_days=90`、`artifact_retention_days=30` | 会话多久没用后自动归档，以及图片、输出和归档等文件保留多少天。设为 0 表示不按时间自动清理 |
| 磁盘 | `emergency_disk_bytes=10737418240` | 数据目录达到这个大小时，不再接收新任务 |

达到不同上限时，会有不同结果：

- **队列、任务文字或磁盘达到上限**：不会加入新任务，Bot 会说明原因。磁盘达到上限后，请清理制品，或提高配置上限。
- **CLI 输出流或最终输出达到硬上限**：插件会终止任务，并保存不超过上限的内容。
- **QQ 文字过长**：QQ 会显示开头、结尾和归档文件名。最终结果没有超过自己的上限时，归档中是完整内容，超过时只有一部分。
- **图片太多或不符合要求**：不符合要求的图片不会发送。合格图片超过 QQ 发送数量时，多余的图片只归档，不发送。Bot 会在结果中说明数量。

插件会检查图片是否位于允许的目录，复制时文件有没有变化，以及图片的格式、能否解码、字节数、像素数和帧数。

受保护的会话不会因长期未用而自动归档，但它的旧图片、任务文件和输出仍会按保留时间清理。

---

## 💬 arXiv 摘要会话

`arxiv_filter` 选出当天的 positive 论文（模型判断你可能感兴趣的论文）后，可以交给 Codex 写摘要。它通过 `codex.enqueue_arxiv_summary` 服务提交任务，只有 `arxiv_filter` 能调用这个服务。

每日推荐任务由系统提交。有人手动发送 `/arxiv` 时，这个人还必须有权使用 `/codex`。日期必须是有效的 `YYYY-MM-DD`，一次最多包含 512 个 `arxiv.org/abs` 或 `arxiv.org/pdf` 链接。

在 `arxiv_summary` 下配置摘要会话：

| 字段 | 默认值 | 用途 |
| --- | --- | --- |
| `label` | `astro-ph` | 会话标签 |
| `cwd` | 与 `default_cwd` 相同 | 工作目录 |
| `methodology` | `arxiv-summary-methodology.md` | 从工作目录读取的方法文件，用来规定摘要怎么写 |

同一批论文不会每次都重新写。插件先去掉链接中的版本号、PDF 后缀和查询参数，统一转换成 HTTPS abs 链接。“源列表日期”和处理后的全部链接都相同，才算同一批：

| 当前情况 | 插件怎样处理 |
| --- | --- |
| 已有成功结果 | 重新发送以前的总结 |
| 任务正在排队或运行 | 发送当前状态 |
| 同一天的链接集合变了 | 创建新任务 |
| 只有失败记录 | 再次创建总结任务 |

第一次使用时，插件会先提交一个内部任务，让 Codex 记住摘要要求，再提交当天的论文。之后每次写摘要，也都会要求 Codex 先读取 `arxiv_summary.methodology` 指向的方法文件。

摘要会话自动受到保护，以默认标签为例，删除它必须发送：

```text
/codex delete astro-ph --force --protected
```

### 让小青以后提起摘要

摘要成功后会照常发到聊天，另外还会把不超过 2000 字的正文交给 `xiaoqing_companion` 的主动素材账本。这样小青以后主动聊天时，可以挑出与你或群里正在做的事相关的内容。

每个收到摘要的聊天都会分别保存素材：群聊写入 `g<群号>`，私聊写入 `u<QQ号>`。这条素材会记录：

- 种类：`arxiv_daily_summary`。
- 标题：“<日期> 的 arXiv 论文摘要”。
- 去重键：`dedupe_key` 为 `arxiv_daily_summary:<日期>`。同一天换一批论文重新写摘要，也只提交一次素材。
- 主题标签：`["arxiv", "astro-ph"]`。
- 过期时间：3 天后。

失败、超时或取消的总结不会提交素材。其他类型任务的结果只发回聊天。账本关闭，或没有安装 `xiaoqing_companion` 时，摘要仍会正常发回聊天，只是不保存素材。

插件开发者可以在任务元数据中使用 `offer` 设置种类、标题、去重键和主题标签。管理器对带有 `offer` 的成功任务都使用同样的规则。

---

## 🛠 小青 agent 任务

`xiaoqing_agent` 可以通过 `codex.agent_task` 服务把编程任务交给 Codex，等任务完成后再告诉你结果。只有 `xiaoqing_agent` 能调用这个服务，发起任务的人还必须有权使用 `/codex`，也就是必须是 Bot 管理员。

- 每个 QQ 会话使用名为 `agent-<会话>` 的 Codex 会话。后续任务使用同一个 thread，也就是同一段 Codex 对话上下文。
- 第一次创建会话时，使用请求中的 `cwd`，没有指定时使用默认工作目录。目录必须位于 `allowed_cwd_roots` 内。会话创建后，后续任务继续使用原来的目录。
- 任务带有 `suppress_delivery` 标记，表示 Codex 不直接发消息。文字和图片路径会交给 agent，再由 agent 告诉你。
- agent 请求可以指定等待时间，没有指定时最多等待 600 秒。等待超时或 agent 任务停止时，排队中的 Codex 任务会移出队列，正在运行的任务及其子进程会被终止。

这些会话也会出现在 `/codex list` 中，你可以用 `/codex status` 查看，用 `/codex cancel` 取消任务。

> [!WARNING]
> 有人使用 `/xc 重置` 时，Core 会清除对应用户或群的数据。`plugin.json` 的 `forget` 让本插件同时删除对应的 `agent-<会话>`，**不保留归档**。管理员用 `/codex create` 建立的会话不属于某个人或群，不受影响。

重置会删除下面这些内容：

- 排队任务和 `sessions.json` 中的会话记录、thread，正在运行的任务也会取消。
- `session/agent-<会话>/`。
- 以前因删除或过期留下的 `deleted_sessions/agent-<会话>-<时刻>/`。
- `outputs/` 中这个会话因输出过长而留下的归档。

`sessions.json.bak` 也会更新成删除后的内容。Codex CLI 自己在 Bot 主机上保存的会话记录不在插件数据目录内，重置时**不会删除**。如果需要彻底清理，管理员还要另外检查 Codex CLI 的本机记录。

---

## 🧳 旅行明信片任务

`xiaoqing_life` 可以让 Codex 绘制小青观测站当天的旅行明信片。它通过 `codex.travel_postcards` 服务提交任务。只有 `xiaoqing_life` 能调用这个服务，Core 也只把这项权限交给系统发起的定时任务，不会直接交给用户。

- 任务固定使用 `life-travel` 会话和同一个 thread。生活插件最多等待 1800 秒，Codex 任务仍受 `job_timeout_seconds` 限制。
- 请求包含提示词和参考图路径，插件用 `--image` 把参考图交给 CLI。`sandbox` 为 `workspace-write` 时，插件还会用 `--add-dir`，允许这次任务写入自己的图片产物目录。
- `travel_model` 指定绘图任务使用的模型，留空时使用 CLI 的默认模型。
- 任务也带有 `suppress_delivery` 标记，不直接发到聊天。文字、图片路径，以及原文件名与图片路径的对应表，都会交给生活插件。

---

## 💾 运行时数据

插件的数据默认保存在 `data/codex/`：

| 路径 | 内容 |
| --- | --- |
| `sessions.json` | 会话标签、工作目录、所有者、thread ID 和任务计数等 |
| `quarantine/sessions-*.json` | 检查失败时保存的状态文件副本 |
| `session/<name>/conversation.jsonl` | 用户任务、Codex 回复和任务状态 |
| `session/<name>/images/` | 已归档的图片，包括因超过发送数量而没有发到 QQ 的图片 |
| `session/<name>/jobs/job-<id>/artifacts/` | 单次任务的临时制品目录，收集图片后删除 |
| `deleted_sessions/<name>-<time>/` | 删除或自动过期后的会话历史。`/xc 重置` 时，会删除对应 agent 会话的归档，见“小青 agent 任务” |
| `outputs/` | Codex CLI 的临时输出，以及因输出过长而保存的归档 |

> [!WARNING]
> `artifacts/` 只用来收集图片。任务结束后，未收集的文件也会一起删除。代码、文档等需要保留的文件，请让 Codex 保存到工作目录。

`sessions.json` 带有格式版本，并且只允许已知字段。启动时，插件会依次检查它和 `.bak`，包括 JSON 语法、数据结构、字段和路径。如果 `sessions.json` 无法使用，但备份可用，就从备份恢复。检查失败的文件会复制到 `quarantine/`。两份都不可用时，插件会从没有会话的状态启动。

手动删除或自动过期时，插件会把历史目录移到 `deleted_sessions/`。重新创建同名会话后，会开始新的历史记录。归档从移过去时开始计算保留时间，到期后会清理，见“命令”中的删除说明。

---

## 🎨 图片结果

每次提交任务时，插件会在任务文字末尾告诉 Codex 图片应该放在哪里。支持 PNG、JPEG、WebP 和 GIF。Codex 可以把图片保存到当前任务的 `artifacts/`，也可以在最终文字中用 Markdown 图片语法或 `图片: <path>` 写出本地图片路径。

插件只检查当前任务的制品，以及最终文字和 Codex 输出事件中出现的图片路径。这些图片必须位于工作目录或制品目录内。检查通过后，插件先把图片复制到会话的图片目录，再作为 OneBot 图片消息发送。单次发送数量有上限，多余的图片只保留在会话目录中。

---

## ⏰ 生命周期

第一次使用 `/codex`，或其他插件第一次请求 arXiv 摘要、agent 或明信片任务时，插件才会创建队列管理器。只发送不带参数的 `/codex` 或 `/codex help` 只显示帮助，不会创建管理器。

卸载插件、重载插件或关闭 Bot 时，`shutdown()` 会按下面的顺序收尾：

1. 停止接收新任务，并清空排队任务。
2. 终止正在运行的 Codex 进程和它启动的子进程。
3. 等待后台处理结束，再保存会话状态。

> [!WARNING]
> 排队任务只保存在内存中，重启后不会自动继续。重载插件或关闭 Bot 前，请先用 `/codex status` 检查。重启后，先检查工作目录里的实际结果，再重新提交未完成的任务。

---

## 🩺 排障

| 现象 | 怎么处理 |
| --- | --- |
| 创建会话失败 | 核对工作目录是不是绝对路径、目录是否存在，以及 `allowed_cwd_roots` 和 Bot 账户权限 |
| CLI 启动失败 | 核对 `codex_bin`、PATH 和 `spawn_timeout_seconds` |
| 任务一直排队 | 用 `/codex status <name>` 查看同标签的任务，再检查 `max_parallel_jobs` 和队列上限 |
| 提示已经达到队列上限 | 等待任务完成，用 `/codex clear <name>` 清空排队任务，或提高上限 |
| 提示达到磁盘上限 | 清理不再需要的制品，或提高 `emergency_disk_bytes` |
| 任务超时或输出超限 | 查看任务状态和运行日志，再核对“资源预算”中的对应设置 |
| 插件无法加载，日志提示缺少 `PIL` | 运行 `python -m pip install -e ".[plugins]"`，再重启 Bot |
| 有图片路径但没有发出图片 | 核对图片是否在工作目录或制品目录内，再检查格式、大小和 QQ 发送数量 |
| arXiv 方法文件读取失败 | 核对 `arxiv_summary.cwd` 与 `methodology`，并确认工作目录中有这个文件 |

---

## ✅ 开发验证

在仓库根目录运行：

```bash
python -m pytest -q tests/plugins/codex
python -m ruff check plugins/codex
python -m mypy plugins/codex
```
