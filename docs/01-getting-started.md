# 01 - 快速开始

中文 | [English](en/01-getting-started.md)

跟着本章做完，你会有一个能在 QQ 里回话的小青：你私聊发 `/echo 你好`，她回 `你好`。这一步不需要模型密钥，先把它跑通，再配置需要模型或外部账号的插件。以下终端命令适用于 Git Bash、macOS 和 Linux。

> [!TIP]
> 想先了解整体架构和术语，可以先浏览 [项目概览](00-overview.md)。如果你已经跑通小青、只需要调整参数或查看插件命令，可以直接跳到 [配置详解](06-configuration.md) 或 [插件使用手册](09-plugins.md)。

整个过程有两个程序在配合：OneBot（例如 NapCatQQ）登录 QQ、收发消息，XiaoQing 处理消息。它们之间有两条路，都通了才能收到回复：

1. **上报**：OneBot 把收到的 QQ 消息交给 XiaoQing。
2. **回复**：XiaoQing 请 OneBot 把回复发到 QQ。

---

## 准备环境

| 项目 | 要求 |
|---|---|
| Python | `3.11+`，可通过 `python` 命令调用 |
| OneBot | OneBot v11 实现，推荐 NapCatQQ |
| 依赖 | 当前环境可通过 pip 安装 `requirements.txt` |
| 网络 | 可访问 QQ 与启用插件所需的第三方服务 |

先执行 `python --version`，看到 `3.11` 或更高版本再继续。安装依赖和启动服务时要用同一个 Python 环境，否则启动时会找不到刚装好的依赖。

---

## 1. 获取源码与安装依赖

```bash
git clone https://github.com/SukiYume/XiaoQing.git
cd XiaoQing
python -m pip install -r requirements.txt
```

最后一条命令正常结束、没有报错，就装好了。后面的命令都在 `XiaoQing` 目录里执行。

`requirements.txt` 包含 Core、默认插件、Pendo Web 和 Jupyter 内核（`ipykernel`）所需的依赖。如果你使用 `pip install` 安装打包版本或按需裁剪依赖，可以按 `pyproject.toml` 里的扩展名组合安装（例如 `python -m pip install ".[plugins,astro]"`）：

| 扩展名 | 用途 |
|---|---|
| `plugins` | 插件常用依赖（`requests`、`beautifulsoup4`、`pillow`、`numpy`、`matplotlib`、`python-dateutil`） |
| `web` | Pendo Web 依赖（默认已包含在核心依赖中，保留独立安装入口） |
| `jupyter` | Jupyter 执行内核（`jupyter-client`、`ipykernel`） |
| `astro` | 天文工具插件（`astropy`、`scipy`） |
| `ssh` | SSH 远程控制插件（`paramiko`） |
| `xiaoai` | 米家与小爱音箱桥接（`miservice`、`qrcode[pil]`） |
| `ml` / `arxiv-ml` | `arxiv_filter` 本地模型推理与训练依赖（`torch`、`transformers` 等） |
| `all` | 全部运行时可选扩展（不含开发与测试工具） |
| `dev` | 开发、测试、类型检查与打包工具（`pytest`、`ruff`、`mypy`、`build` 等） |

下面这些功能还要另外准备，暂时不用可以跳过：

- arXiv Filter 在本机筛论文时，从 `plugins/arxiv_filter/best_model/` 读取模型。运行 `python -m pip install ".[arxiv-ml]"` 安装所需依赖。
- Flickr、Wolfram|Alpha、语音和其他调用外部 API 的插件，需要对应服务的凭据。

---

## 2. 创建配置

XiaoQing 有两个配置文件：`config.json` 放可以公开的运行设置，`secrets.json` 放 token、密钥和管理员 QQ。先从示例各复制一份：

```bash
cp config/config.json.example config/config.json
cp config/secrets.json.example config/secrets.json
```

如果你用的是 Windows PowerShell，改用这两条：

```powershell
Copy-Item config/config.json.example config/config.json
Copy-Item config/secrets.json.example config/secrets.json
```

### 公开配置

打开 `config/config.json`，先核对下面这些字段。这里只列出重点，文件里的其他字段照样保留：

```json
{
  "bot_name": "小青",
  "command_prefixes": ["/"],
  "require_bot_name_in_group": true,
  "enable_ws_client": false,
  "enable_inbound_server": true,
  "onebot_http_base": "http://127.0.0.1:11001",
  "inbound_http_base": "http://127.0.0.1:12000",
  "inbound_trusted_tls_proxy": false,
  "timezone": "Asia/Shanghai",
  "logging": {"level": "INFO", "levels": {}, "console": true, "file": true, "keep_days": 5},
  "plugins": {
    "smalltalk_provider": "xiaoqing_chat"
  }
}
```

两个地址方向相反，填的时候容易弄混：

| 字段 | 谁在监听 | 用来做什么 |
|---|---|---|
| `inbound_http_base` | XiaoQing | 接收 OneBot 上报的消息 |
| `onebot_http_base` | OneBot | 接收 XiaoQing 要发出的回复 |

> [!WARNING]
> 示例文件中的 `default_group_ids` 是占位值 `123456789`。定时任务没有指定群时会向这些群发送消息，启动前请改成自己的群号或留空 `[]`。

示例文件里还有两项控制小青主动发消息的设置，第一次部署可以保持空列表 `[]`。它们都用到“账本”：每个人或每个群各有一本，记着小青可以主动提起的素材。

- `plugins.xiaoqing_companion.default_on`：列出默认打开账本的人或群。账本开着的人，小青会主动私聊。
- `plugins.arxiv_filter.offer_scopes`：列出每天筛出的论文还要递进哪些账本。

要填时，一个人写成 `u<QQ号>`，一个群写成 `g<群号>`，例如 `["u123456789"]`。也可以不填，由本人私聊发 `/companion on` 打开自己的账本。

### 敏感配置

在 `config/secrets.json` 里至少改好下面两项，其他字段保留：

```json
{
  "inbound_token": "replace-with-a-random-secret",
  "admin_user_ids": [123456789]
}
```

- `inbound_token`：OneBot 上报消息时要出示的 token，换成一串足够长的随机字符。下一节在 OneBot 里填同一个值。
- `admin_user_ids`：Bot 管理员的 QQ 号，换成你自己的。管理员能使用 `/reload` 等管理命令。

> [!WARNING]
> `config/secrets.json` 只保存在部署主机上，读取权限按运行 Bot 的账号设置。项目的 Git 忽略规则已包含这个文件，不要绕过规则把它提交进仓库。

改完后，检查两个文件是不是有效的 JSON：

```bash
python -c "import json; [json.load(open(f'config/{name}.json', encoding='utf-8')) for name in ('config', 'secrets')]"
```

没有任何输出就说明格式正确。`JSONDecodeError` 会给出出错的行和列，常见原因是少了逗号或引号。

首次启动前先把两个文件都写完整。服务运行期间要改密钥，按 [配置详解的配置热重载](06-configuration.md#配置热重载) 操作。

### AI 插件配置

只想先跑通 `/echo`，可以跳过这一节。`xiaoqing_chat`、Pendo AI 解析和其他要调用模型的功能都从同一处读取设置，分三层：

1. `ai.providers`：模型服务的地址。
2. `ai.models`：给某个服务上的模型起一个名字。
3. 插件的 `ai.routes`：插件的这项用途依次使用哪些模型。

下面让 `xiaoqing_chat` 用 DeepSeek 聊天，写在 `config/config.json` 里：

```json
{
  "ai": {
    "providers": {
      "deepseek": {
        "api_base": "https://api.deepseek.com",
        "endpoint_path": "/chat/completions"
      }
    },
    "models": {
      "deepseek-flash": {
        "provider": "deepseek",
        "model": "deepseek-flash",
        "modalities": ["text"]
      }
    }
  },
  "plugins": {
    "xiaoqing_chat": {
      "ai": {
        "routes": {
          "chat": {
            "models": ["deepseek-flash"]
          }
        }
      }
    }
  }
}
```

对应的 API Key 写在 `config/secrets.json` 里，服务名要和上面一致：

```json
{
  "ai": {
    "providers": {
      "deepseek": {
        "api_key": "replace-with-provider-key"
      }
    }
  }
}
```

完整字段、一个模型失败时换下一个的规则（fallback）、插件配置和安全边界，见 [配置详解](06-configuration.md)。

---

## 3. 配置 OneBot

先在下面两种接入方式里选一种。第一次部署建议用被动 Inbound，示例配置已经按它写好。

| 方式 | 谁发起连接 | 消息怎么到 XiaoQing |
|---|---|---|
| 被动 Inbound | OneBot | OneBot 向 XiaoQing 推送 |
| 主动 WebSocket | XiaoQing | XiaoQing 连到 OneBot 接收 |

这里会用到两个 token，各管一个方向：

| token | 方向 | 怎么填 |
|---|---|---|
| `inbound_token` | OneBot 发给 XiaoQing | 填进 OneBot 上报时的 `Authorization` 请求头 |
| `onebot_token` | XiaoQing 发给 OneBot | 和 OneBot 一侧的 token 相同 |

XiaoQing 向 OneBot 发起的请求有两种：HTTP Action（用 HTTP 请 OneBot 做一件事，例如发消息）和主动 WebSocket。它们都使用 `config/secrets.json` 顶层的 `onebot_token`，两种接入方式都适用。OneBot 启用了 Bearer 鉴权，就在这里填相同的 token；没有启用，就保持空字符串。

`secrets.json` 有效时，空字符串表示双方约定匿名连接。文件损坏或读不了时，XiaoQing 不会改用匿名连接，主动 WebSocket 和 HTTP Action 都会停用。

### 被动 Inbound

在 OneBot 里完成两项设置，正好对应开头说的两条路。

**上报**：把 HTTP 上报地址设为 `http://127.0.0.1:12000/event`，并加上以下请求头，其中的 token 换成你的 `inbound_token`：

```http
Authorization: Bearer replace-with-a-random-secret
Content-Type: application/json
```

**回复**：开启 OneBot 的 HTTP API（NapCat 的 HTTP 服务），监听 `onebot_http_base` 里的端口，上面的配置是 `11001`。这里使用的 token 是 `onebot_token`。

XiaoQing 一侧对应的配置是：

```json
{
  "enable_ws_client": false,
  "enable_inbound_server": true,
  "onebot_http_base": "http://127.0.0.1:11001",
  "inbound_http_base": "http://127.0.0.1:12000"
}
```

标准上报的正常响应是 `{}`，回复经 OneBot 的 action API 实际发送，不放在响应里。所以只配上报、没配回复，她能收到消息，但发不出回复。

> [!WARNING]
> XiaoQing 用 Bearer token 验证上报，OneBot 必须能自定义 `Authorization` 请求头。OneBot 的 `secret`/`X-Signature` 是另一种 HMAC 签名，只配置它会收到 401。无法自定义请求头时，可以改用 WebSocket 接入。

OneBot 也可以连到 XiaoQing 的 WebSocket `/ws` 上报。HTTP `/event` 与 WebSocket `/ws` 使用同一个 `inbound_token`，也共用同一个有上限的等待队列：同一会话的消息按到达顺序处理，队列满时拒绝新事件。只要启用了其中任何一个入口，`inbound_token` 就不能为空，否则 XiaoQing 启动失败。

做开发验收时，测试客户端可以发送 `X-XiaoQing-Response-Mode: actions`。XiaoQing 会把要执行的动作放进响应 `{"actions": [...]}`，由客户端自己执行。本地命令矩阵使用这种模式，日常接入 OneBot 不需要它。

### 主动 WebSocket

这种方式由 XiaoQing 连接 OneBot。在 OneBot 中开启 WebSocket 服务，让 `onebot_ws_uri` 指向它：

```json
{
  "enable_ws_client": true,
  "enable_inbound_server": false,
  "onebot_ws_uri": "ws://127.0.0.1:11000/ws",
  "onebot_http_base": "http://127.0.0.1:11001"
}
```

### 网络边界

Inbound 默认只监听本机回环地址（loopback，即 `127.0.0.1`），其他机器连不上。OneBot 和 XiaoQing 在同一台主机时保持默认即可。

> [!WARNING]
> XiaoQing 自己不提供 HTTPS/WSS。公网部署要用 Nginx 或 Caddy 处理 HTTPS/WSS，再把流量转发到本机回环地址。只有在受控的跨容器网络里，才设置 `inbound_trusted_tls_proxy: true` 来监听其他地址，同时用防火墙限制谁能连进来。

---

## 4. 启动服务

先启动 OneBot，再从项目根目录启动 XiaoQing：

```bash
python main.py
```

默认配置下，日志同时输出到控制台和 `logs/xiaoqing.log`。使用被动 Inbound 启动成功时，你会依次看到类似下面的内容（节选；时间、目录、版本和插件数量以你的实例为准）：

```text
2026-11-30 09:00:00 [INFO] [-] core.config: config.loaded config_status=valid secrets_status=valid
2026-11-30 09:00:00 [INFO] [-] core.log: 日志系统初始化完成 level=INFO dir=<运行目录>/logs keep_days=5
2026-11-30 09:00:03 [INFO] [-] core.plugin_generation: plugin.loaded plugin=echo version=0.2.0
2026-11-30 09:00:07 [INFO] [-] plugins.pendo.web.server: web.started host="<9ch #919e9389>" port=12001
2026-11-30 09:00:17 [INFO] [-] core.server: inbound.listening port=12000 http=true ws=true
```

按这个顺序核对：

| 日志 | 说明 |
|---|---|
| `config.loaded` | 两个配置都已读取，`config_status` 和 `secrets_status` 都应是 `valid`。这一行早于日志文件创建，只出现在控制台 |
| `日志系统初始化完成` | 日志开始写入文件，这一行带生效的级别、日志目录和保留份数 |
| `plugin.loaded` | 每个加载成功的插件一行，合起来就是插件加载列表。加载出错的插件记为 `plugin.load.failed` |
| `web.started` | Pendo Web 等插件自带的网页服务已经启动 |
| `scheduler.jobs.replaced` | 调度器已登记插件定时任务，`count` 是任务数量 |
| `inbound.listening` 或 `ws.connected` | 前者表示被动 Inbound 已开始监听，后者表示主动 WebSocket 已连上 OneBot |

使用被动 Inbound 时，可以先确认 XiaoQing 这一侧正常，再去 QQ 里测试。另开一个终端，把 token 换成你的 `inbound_token`：

```bash
curl -H "Authorization: Bearer replace-with-a-random-secret" http://127.0.0.1:12000/health
```

返回的 JSON 里有 `"status": "ok"`，就说明服务正常。返回 `{"status": "unauthorized"}` 说明 token 不一致，连接被拒绝则说明 XiaoQing 还没监听这个端口。

在前台运行时按 Ctrl+C 停止，等日志里出现 `shutdown.done` 就是正常关闭了。

### 安装 wheel 后启动

安装 wheel 后，在含有 `config/` 的运行目录里执行 `xiaoqing`，也可以用 `xiaoqing --root <目录>` 指定这个目录。先在该目录里按同版本的示例创建 `config/config.json` 和 `config/secrets.json`：[公开配置示例](../config/config.json.example) · [密钥模板](../config/secrets.json.example)。两种安装方式都从运行目录读取配置，日志也写在这里。使用示例配置时，数据会写进运行目录的 `data/`。

> [!WARNING]
> 相对的 `data_root` 从运行目录算起，所以换了运行目录或 `--root`，数据目录也会跟着换。绝对路径不受影响，`--root` 不会改变它。启动测试实例前，先检查 `data_root`，确认它指向单独的测试目录，避免改动正式数据。

### Windows 生产启动

Windows 生产环境通过 `scripts/` 中的三个脚本从项目根目录启动 Bot。双击 `run-bot.vbs` 后，它们依次调用：

```mermaid
flowchart LR
    A["run-bot.vbs"] --> B["run-bot-monitor.ps1"]
    B --> C["run_process_with_\nrotating_logs.py"]
    C --> D["python main.py"]
```

监控器在后台运行，Bot 退出后会自动重新启动它。它从当前 `PATH` 找 Python，并从 `config/config.json` 读取 NapCat 账号与可选的 MKL threading 配置。NapCat 默认位于 XiaoQing 目录旁边的 `NapCat.Shell\NapCatWinBootMain.exe`。

Bot 的标准输出写入 `logs/bot-monitor.log`，标准错误写入 `logs/bot-monitor-error.log`。生产配置在 `logging` 中设 `"console": false`，这样读到配置之后，日志只写进 `logs/xiaoqing.log`。上面两个文件里留下的是：

- 读到配置之前写到控制台的日志。`config.json` 无效、日志目录建不了时的诊断都在 `bot-monitor.log` 里。
- 日志写不出去时的 `log.output_failed`，在 `bot-monitor-error.log` 里。
- 直接打印到标准输出、标准错误的内容。

同步脚本、启动参数和部署目录的说明，见 `scripts/` 中对应文件的注释与帮助输出。

要重启 Windows 生产环境，按这个顺序操作：

1. 双击 `scripts/stop-bot.vbs`。
2. 等待监控器、Bot 与 NapCat 已停止的完成提示 `XiaoQing monitor, Bot, and NapCat have stopped.`。
3. 双击 `scripts/run-bot.vbs` 启动新进程。
4. 在 `logs/xiaoqing.log` 里找到新的 `日志系统初始化完成` 一行，确认新进程已经启动。

停服脚本只停当前这份部署。它用这份仓库专属的互斥量和命令行里的绝对路径核对身份，只停止该仓库的 PowerShell 监控器、负责写日志的 Python 进程、`main.py` 与指定的 NapCat 进程树。重复双击会返回同一个完成结果。

如果监控器是从提升权限的 SSH、计划任务或管理员终端启动的，普通权限可能读不到它的身份。连续读取失败后，停服脚本会弹出一次 UAC。提升权限后的进程会重新核对全部身份，再停止进程树。

---

## 5. 首次验证

先在 QQ 私聊里给小青发送 `/echo 你好`。收到 `你好`，说明上报和回复两条路都通了，这一步无需模型密钥。没有收到时，按下面的 [服务消息响应排查](#服务消息响应排查) 逐项检查。

接着用 `admin_user_ids` 中的 QQ 私聊小青，依次发送：

```text
/help
/plugins
/metrics
/help bot_core
/help pendo
/help xiaoqing_chat
```

`/help` 列出可用命令，`/plugins` 列出已加载的插件，`/metrics` 显示运行指标，`/help <插件>` 显示这个插件的命令。命令帮助来自 Manifest，也就是每个插件目录里的 `plugin.json`，显示当前加载版本的入口、参数、权限、场景和样例。

然后验证核心插件：

```text
/xc 你好
/pendo
/pendo todo list
/arxiv
```

`/xc` 需要先按上文“AI 插件配置”配好模型和密钥，否则无法生成回复。

---

## 上线前验证

改过代码或准备上线时，再做这一节的检查。

### 自动化门禁

在项目根目录依次执行以下命令，每条都应正常通过：

```bash
python -m compileall -q core plugins tests
python -m pytest -n 2
python -m ruff check .
python scripts/format_code.py --check
python -m mypy core plugins
git diff --check
```

### 完整 UAT

UAT 是完整的验收测试：启动一个真实的 XiaoQing 进程，给它发测试消息，再核对结果。第一条命令只输出计划，不启动服务；第二条才真正执行：

```bash
python scripts/run_full_uat.py --plan-only
python scripts/run_full_uat.py
```

UAT 用当前环境的解释器启动真实的 `python main.py --root <报告目录>/runtime`。运行目录里是按本机配置改写的测试配置和一份密钥副本，插件数据也放在那里，仓库里的 `config/` 不改动。各阶段按顺序执行，最后 UAT 正常停机并删掉密钥副本。启动等待期间被中断时，它也会结束测试服务的整个进程树。

临时配置会关闭后台排程和正式环境的 HTTP 投递。显式启用外部矩阵场景或聊天质量探针时，这些检查可以访问已配置的外部服务。

- 关闭插件定时任务（`enable_plugin_schedules=false`）。
- 关闭主动 HTTP 投递（`onebot_http_base` 置空）。
- 清空默认通知群。

`--include-external` 只控制命令矩阵里的外部场景。

| 阶段 | 内容 |
|---|---|
| `ws-matrix` / `http-matrix` | 通过 WebSocket 与 HTTP Inbound 执行全部 Manifest 命令的正确样例、错误样例、权限和场景 |
| `core-pressure` | Core 并发、过载与恢复压测 |
| `chat-quality` | 真实模型聊天质量探针，需要 `--include-chat-quality` 显式开启，开启后排在 `core-pressure` 之后 |
| `compileall` / `ruff` / `format` / `mypy` | 编译检查、Ruff、格式检查与类型检查 |
| `pytest` | 全量测试 |
| `diff` | `git diff --check`, `git diff --cached --check` |

报告位于 `test_reports/runs/project/full-uat-*/reports/FULL_UAT_REPORT.md`。常用选项：

| 选项 | 作用 |
|---|---|
| `--plan-only` | 只输出计划，不启动服务 |
| `--phases ws-matrix,pytest` | 只执行指定阶段 |
| `--matrix-plugins <插件>` / `--matrix-codes <命令码前缀>` / `--matrix-kinds <类型>` | 命令矩阵定点复测 |
| `--include-external --scenario-fixtures <文件>` | 加入依赖外部服务的业务场景 |
| `--include-chat-quality` | 加入消耗模型额度的聊天质量阶段 |
| `--output <目录>` | 指定报告目录 |

> [!WARNING]
> UAT 被强制终止时，报告目录的 `runtime/config/secrets.json` 里可能留下密钥副本，请手动删掉。

---

## 常见问题

### 启动后立即退出

1. 先看控制台输出，Windows 生产启动链下看 `logs/bot-monitor.log`。读到配置之前日志只写控制台，`logs/xiaoqing.log` 里没有这几行。
2. 看到 `config.source.missing source=config`，说明运行目录下没有 `config/config.json`，按上文从 `.example` 复制一份。
3. 看到 `config.source.invalid source=config`，说明配置无效。带 `error.lineno`、`error.colno` 时是 JSON 语法错误，按行列号修改；带 `field_errors` 时，后面每条 `config.field.invalid` 给出出错的字段路径 `field` 和错误类型 `error_type`。
4. 启用了 Inbound 时，检查 `inbound_token` 是否为空、`secrets.json` 是否缺失或无效，以及 Inbound 端口是否已被占用。任何一种情况都会让启动失败。
5. 最后一行 `process.failed` 是退出的原因。它的 `error.at` 指向 `core/log.py` 时，检查运行目录下的 `logs/` 能否创建和写入。
6. Windows 生产启动链的监控器会按逐渐变长的间隔反复重启 Bot。改好配置后，可以等下一次重启，也可以按上文的重启流程手动重启。

事件含义见 [配置详解的启动时读不到有效配置](06-configuration.md#启动时读不到有效配置)。

### 服务消息响应排查

发了 `/echo 你好` 却没有回复时，沿着消息经过的路检查：

1. 确认 OneBot 与 XiaoQing 进程均处于运行状态。
2. 核对 Inbound URL 或主动 WebSocket URI。
3. 核对上报的 Authorization Bearer 请求头与 `inbound_token`，再核对回复通道的 `onebot_token`。
4. 在 `logs/xiaoqing.log` 中查找连接状态和 request ID，也就是每行第二个方括号里的编号。没有 `message.received`，先查上报；有 `send.start` 却没有 `send.done`，先查回复通道。
5. 收到 `操作失败：…` 时，用它带的 request ID 找到对应的 `public_error` 行和这一轮的其他日志。
6. 收到 secret 待确认通知时，核对里面的字段路径，确认无误后发送 `/reload`。
7. 日志同时出现 `config.source.invalid source=secrets status=inconsistent` 和 `ws.client.stopped` 时，检查 `secrets.json` 是否缺失、损坏，或与 `config.json` 同时发生了变化。然后停止服务，保存完整的两个配置文件，再重新启动。启动时会重新读取这两个文件，确认新的凭据。

### 群聊命令响应排查

1. 确认消息以命令前缀开头，或者叫到了 Bot 名称。
2. 确认这条命令允许在群聊里使用。
3. 确认你的 QQ 有这条命令要求的管理员权限。
4. 用 `/help <命令>` 查看它允许的场景与权限。

### 普通聊天回复较少

1. 确认 `plugins.smalltalk_provider` 指向你想用的插件。
2. 检查当前群是否处于静音状态。
3. 在 `xiaoqing_chat` 的日志里检查 attention（要不要理会这条消息）、频率控制和行为规划的结果。

### 端口绑定异常

1. 核对 `onebot_http_base`、`onebot_ws_uri`、`inbound_http_base` 和 Pendo Web 端口。
2. 确认每个监听地址只由一个服务占用。
3. 调整配置后重新启动服务。

### Pendo Web 登录页持续出现

1. 执行 `/pendo web status`。
2. 执行 `/pendo web token` 获取登录码，兑换期是 7 天。
3. 在登录页兑换登录码，并允许浏览器保存 Cookie。
4. 查看 Pendo Web 日志中的 session 校验结果。

### AI 插件调用异常

1. 核对 `config.ai.providers`、`config.ai.models` 与插件 route 中的名字是否对得上。
2. 核对 `secrets.ai.providers.<provider>.api_key`。
3. 检查代理、网络、配额和模型服务（provider）的状态。
4. 在插件日志里查看 route、profile，以及 `public_error` 的 `reason_code`（模型服务的错误类别），据此找到出错的请求。

---

## 下一步

- 生产参数与安全设置：[配置详解](06-configuration.md)
- 插件功能入口：[插件使用手册](09-plugins.md)
- 消息排障：[消息处理流程](08-message-flow.md)
