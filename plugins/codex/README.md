# 🤖 Codex

`codex` 通过 QQ 私聊或群聊管理本机 Codex CLI 后台任务，结果发回发起任务的私聊或群。每个会话标签保存独立的工作目录、Codex thread、任务队列和对话记录。同一标签串行执行，不同标签可并行执行。

---

## 🔐 使用条件

- 本机已安装 Codex CLI 并已登录，Bot 进程的账户能直接运行它；可执行文件默认为 `codex`，可用 `codex_bin` 指定路径。
- Pillow 用于校验图片产物，随 `python -m pip install -e ".[plugins]"` 安装；它在 Manifest 中是可选依赖，缺失时插件仍会加载，文本任务照常运行，图片产物校验不可用。

---

## 🔐 权限与运行边界

Manifest 将 `/codex` 标记为 `admin_only: true`，支持私聊和群聊。群里的任务进度和结果全群可见。可用用户来自 `config/secrets.json` 的 `admin_user_ids`。

Codex CLI 以 Bot 进程身份启动，文件系统权限由 Bot 账户、`sandbox`、`approval_policy` 和工作目录共同决定。`danger-full-access` 会授予 CLI Bot 账户可达的文件系统权限。建议采用受控的 `allowed_cwd_roots`、可信管理员列表和专用工作目录。

---

## ⌨️ 命令

<!-- manifest-command-aliases:start -->
| 功能 | 推荐入口 | Manifest 等价别名 |
| --- | --- | --- |
| Codex 会话队列 | `/codex` | 仅此入口 |
<!-- manifest-command-aliases:end -->

| 用法 | 说明 |
| --- | --- |
| `/codex create <name> [cwd:<path>]` | 创建会话 |
| `/codex <name> <任务>` | 向会话提交任务 |
| `/codex list` | 列出会话 |
| `/codex status [name]` | 查看全部或指定会话状态 |
| `/codex cancel <name> [job_id]` | 取消运行任务或移除排队任务 |
| `/codex clear <name>` | 清空指定会话的排队任务 |
| `/codex delete <name> [--force] [--protected]` | 删除会话并归档历史 |
| `/codex help` | 显示本地帮助 |

子命令别名：

- `create`：`new`、`创建`。
- `list`：`ls`、`列表`。
- `status`：`状态`。
- `cancel`：`stop`、`取消`、`停止`。
- `clear`：`清空`。
- `delete`：`del`、`remove`、`rm`、`删除`。
- `help`：`帮助`、`?`。

Windows 路径建议使用 `/`，例如 `C:/workspace/project`。Linux 和 macOS 使用对应的绝对路径。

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

省略 `default_cwd` 时，插件使用 `data/codex/workspaces/`。省略 `allowed_cwd_roots` 时，该列表包含默认工作目录。`sandbox` 接受 `read-only`、`workspace-write`、`danger-full-access`。`approval_policy` 接受 `untrusted`、`on-failure`、`on-request`、`never`。`protected_sessions` 默认为空，列出的会话标签需要 `/codex delete … --protected` 才能删除；arXiv 摘要会话的标签自动加入其中。

---

## 📌 资源预算

配置读取器会校验字段类型，并将整数限制在代码定义的安全范围内。主要默认值如下：

| 类别 | 字段与默认值 | 作用 |
| --- | --- | --- |
| 队列 | `max_parallel_jobs=2`、`per_session_queue_limit=10`、`emergency_queue_limit=1000` | 控制全局并行和会话队列规模 |
| 提示 | `max_prompt_chars=200000` | 限制单个用户任务与内部任务的提示长度 |
| 进程 | `spawn_timeout_seconds=30`、`job_timeout_seconds=3600` | 控制 CLI 创建和任务执行时限 |
| 输出 | `max_stdout_bytes=16777216`、`max_stderr_bytes=4194304`、`max_json_line_bytes=1048576` | 限制进程输出流和单条 JSON 事件 |
| 结果 | `max_final_output_bytes=8388608`、`max_qq_text_chars=60000` | 控制最终结果归档和 QQ 文本预览 |
| 扫描 | `artifact_scan_max_entries=5000`、`artifact_scan_max_depth=8` | 控制作业制品目录遍历 |
| 图片 | `max_image_artifacts=20`、`max_image_bytes=20971520`、`max_image_total_bytes=104857600` | 控制候选图片数量和字节规模 |
| 解码 | `max_image_pixels=40000000`、`max_image_frames=120`、`max_qq_images=10` | 控制图片解码复杂度和 QQ 投递数量 |
| 保留 | `session_ttl_days=90`、`artifact_retention_days=30` | 归档过期会话并回收任务制品 |
| 磁盘 | `emergency_disk_bytes=10737418240` | 为数据目录设置紧急容量阈值 |

输出流或最终输出达到硬预算时，插件终止任务并保存有界记录。QQ 文本达到预览预算时，完整结果进入本地归档，QQ 收到截取内容和归档位置。图片需要通过路径归属、文件身份、格式、解码、字节、像素与帧数检查。

---

## 💬 arXiv 摘要会话

`arxiv_filter` 通过 `codex.enqueue_arxiv_summary` 服务把当天 positive 论文交给固定会话。该服务只允许 `arxiv_filter` 调用：定时推荐由系统发起，用户手动触发 `/arxiv` 时，发起人需有权使用 `/codex`。输入日期采用有效的 `YYYY-MM-DD`，单次最多包含 512 个 `arxiv.org/abs` 或 `arxiv.org/pdf` 链接。

摘要会话由 `arxiv_summary` 配置：`label` 是会话标签，默认 `astro-ph`；`cwd` 是工作目录，默认同 `default_cwd`；`methodology` 是方法文件，默认 `arxiv-summary-methodology.md`。

插件会把版本号、PDF 后缀和查询参数统一为 HTTPS abs 链接，并以“源列表日期 + 规范化链接集合”作为任务身份：

- 已有成功结果：重发历史总结。
- 已有排队或运行任务：发送当前状态。
- 同一日期出现新链接集合：创建新任务。
- 已有失败记录：再次创建总结任务。

总结任务成功后，摘要照常发出，正文（至多 2000 字）还递进收到它的每个会话的 `xiaoqing_companion` 主动素材账本：群里收到的进这个群的 `g<群号>`，私聊收到的进那个人的 `u<QQ号>`。种类 `arxiv_daily_summary`，标题“<日期> 的 arXiv 论文摘要”，`dedupe_key` 是 `arxiv_daily_summary:<日期>`，同一天换了链接集合再写一份也只递一次；主题标签 `["arxiv", "astro-ph"]`；3 天后过期。小青主动开口时对着这个人或这个群在做的事挑相关的一段说。失败、超时和取消的任务不递；其他任务的结果只发回会话。账本关着或没装 `xiaoqing_companion` 时，摘要也只发回会话。这件事由任务元数据里的 `offer`（种类、标题、去重键、主题标签）决定，管理器对带它的任何任务都这样做。

首次使用会话时，插件先提交一条内部初始化任务建立摘要规则，再提交当天总结。每次总结任务都要求 Codex 读取 `arxiv_summary.methodology` 指向的方法文件。摘要会话自动加入受保护会话列表，以默认标签为例，删除它使用：

```text
/codex delete astro-ph --force --protected
```

---

## 🛠 小青 agent 任务

`xiaoqing_agent` 通过 `codex.agent_task` 服务把编程任务交给 Codex 并等待结束。该服务只允许 `xiaoqing_agent` 调用，并且只在消息发起人本身有权使用 `/codex`（即 Bot 管理员）时可用。

- 每个 QQ 会话使用一个名为 `agent-<会话>` 的 Codex 会话，后续任务沿用同一个 thread。会话不存在时按请求的 `cwd`（须在 `allowed_cwd_roots` 内）或默认工作目录创建。
- 任务带 `suppress_delivery` 标记，结果文本与图片产物路径交还 agent，由 agent 转述，Codex 不单独往聊天里发送。
- agent 等待超时或任务被停止时，排队中的任务直接出队，运行中的任务走统一的进程树取消。

这些会话同样出现在 `/codex list` 中，可用 `/codex status`、`/codex cancel` 管理。

有人 `/xc 重置` 时（Core 的忘掉一个范围，`plugin.json` 声明了 `forget`），这个会话的 `agent-<会话>` 整个删掉，不留归档：排队的任务丢弃、运行中的取消，`sessions.json` 里的记录和 thread、`session/agent-<会话>/`、以前删除或过期时留下的 `deleted_sessions/agent-<会话>-<时刻>/` 和 `outputs/` 里这个会话的超长输出归档都删掉，`sessions.json.bak` 也写成删后的一份。Codex CLI 自己在本机保存的会话记录不在插件数据目录里，不随之删除。管理员用 `/codex create` 建的会话不属于哪个人或哪个群，不受影响。

---

## 🧳 旅行明信片任务

`xiaoqing_life` 的定时任务通过 `codex.travel_postcards` 服务请 Codex 画小青观测站当天的旅行明信片。该服务只允许 `xiaoqing_life` 调用，并且只签发给定时任务的系统主体。

- 任务在固定会话 `life-travel` 里执行，沿用同一个 thread，单次时限 1800 秒。
- 请求带提示词和参考图路径，参考图以 `--image` 交给 CLI。`sandbox` 为 `workspace-write` 时，这次任务的图片产物目录以 `--add-dir` 加入可写范围。
- `travel_model` 指定这类任务使用的模型，留空时使用 CLI 默认模型。
- 任务带 `suppress_delivery` 标记：结果文本、图片产物路径和按原文件名索引的图片表交还生活插件，Codex 不往聊天里发送。

---

## 💾 运行时数据

数据根目录默认为 `data/codex/`：

| 路径 | 内容 |
| --- | --- |
| `sessions.json` | 会话标签、工作目录、所有者、thread ID 和任务计数 |
| `quarantine/sessions-*.json` | 校验异常的状态快照 |
| `session/<name>/conversation.jsonl` | 用户任务、Codex 回复和任务状态事件 |
| `session/<name>/images/` | 已归档的图片（超过单次发图上限的只归档不发） |
| `session/<name>/jobs/job-<id>/artifacts/` | 单次任务的制品目录 |
| `deleted_sessions/<name>-<time>/` | 删除会话后的历史归档（忘掉一个范围时，这个范围的 agent 会话的归档删掉，见“小青 agent 任务”） |
| `outputs/` | Codex CLI 临时输出 |

状态文件采用版本化字段白名单。加载时依次验证主文件与 `.bak` 的语法、结构、字段和路径。主文件无效且备份有效时恢复备份。主副本均不可用的快照进入 `quarantine/`。运行时以安全状态继续启动。删除会话会移动历史目录。重建同名会话会创建新的记录链。

---

## 🎨 图片结果

插件会在任务提示末尾附加图片输出约定。Codex 可将图片保存到当前任务的 `artifacts/`，或在最终文本中使用 Markdown 图片语法和 `图片: <path>` 显式引用本地文件。

结果投递过程只处理当前任务制品，以及最终文本和 Codex 事件流里出现的图片路径（都必须在工作目录或制品目录内）。校验通过的图片复制到会话图片目录，然后作为 OneBot 图片段发送。

---

## ⏰ 生命周期

插件在首次命令、arXiv 服务或 agent 任务服务调用时创建进程内 manager。配置代次变化会更新并行度和资源预算。卸载、重载或 Bot 关闭时，`shutdown()` 停止接收任务、取消运行进程树、等待 worker 收尾并保存状态。

---

## 🩺 排障

| 现象 | 检查项 |
| --- | --- |
| 创建会话失败 | 核对绝对路径、`allowed_cwd_roots` 和 Bot 账户目录权限 |
| CLI 创建失败 | 核对 `codex_bin`、PATH 与 `spawn_timeout_seconds` |
| 任务持续排队 | 核对同标签运行任务、并行度和队列上限 |
| 任务超时或输出超限 | 查看任务状态、运行日志和对应资源预算 |
| 图片仅出现在文本中 | 核对制品目录、显式路径、文件格式和图片预算 |
| arXiv 方法文件读取失败 | 核对 `arxiv_summary.cwd` 与 `methodology` |

---

## ✅ 开发验证

在仓库根目录运行：

```bash
python -m pytest -q tests/plugins/codex
python -m ruff check plugins/codex
python -m mypy plugins/codex
```
