# 🚀 01 - 快速开始

中文 | [English](en/01-getting-started.md)

本章从全新源码目录开始，完成依赖安装、配置创建、OneBot 接入、服务启动和首次验证。
命令示例适用于 Git Bash、macOS 和 Linux。

---

## ⚙️ 准备环境

| 项目 | 要求 |
|---|---|
| Python | `3.11+`，可通过 `python` 命令调用 |
| OneBot | OneBot v11 实现，推荐 NapCatQQ |
| 依赖 | 当前环境可通过 pip 安装 `requirements.txt` |
| 网络 | 可访问 QQ 与启用插件所需的第三方服务 |

Python 环境、虚拟环境和依赖安装方式由使用者管理。
XiaoQing 的统一启动命令为 `python main.py`。

---

## ⚙️ 1. 获取源码与安装依赖

```bash
git clone https://github.com/SukiYume/XiaoQing.git
cd XiaoQing
python -m pip install -r requirements.txt
```

根依赖清单覆盖 Core、默认插件、Pendo Web 和 Jupyter 内核（`ipykernel`）。
以下能力需要额外运行资源：

- arXiv Filter 的本地推理需要 `plugins/arxiv_filter/best_model/` 模型资产，以及 `requirements.txt` 末尾注释的可选依赖（`torch`、`transformers` 等，也可执行 `python -m pip install ".[arxiv-ml]"` 安装）。
- Flickr、Wolfram|Alpha、语音和其他外部 API 插件需要对应服务凭据。

---

## ⚙️ 2. 创建配置

```bash
cp config/config.json.example config/config.json
cp config/secrets.json.example config/secrets.json
```

### 公开配置

首次启动重点核对 `config/config.json` 中的以下字段：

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

示例文件中的 `default_group_ids` 是占位值 `123456789`。定时任务没有指定群时向这些群发送消息，请改成自己的群号或留空 `[]`。

示例文件中的 `plugins.xiaoqing_companion.default_on` 和 `plugins.arxiv_filter.offer_scopes` 留空 `[]`：前者是默认打开主动素材账本的人或群，账本开着的人小青会主动私聊；后者是每天筛出的论文还要递进的账本。要填时写成 `u<QQ号>`（一个人）或 `g<群号>`（一个群），例如 `["u123456789"]`；也可以不填，由本人私聊发 `/companion on` 打开自己的账本。

### 敏感配置

`config/secrets.json` 至少设置 Inbound 鉴权 token 和管理员 QQ：

```json
{
  "inbound_token": "replace-with-a-random-secret",
  "admin_user_ids": [123456789]
}
```

将 `config/secrets.json` 保存在部署主机，并为文件设置与 Bot 进程相匹配的读取权限。
项目的 Git 忽略规则覆盖正式 secrets 文件。

首次部署在启动前写好完整配置。
服务运行期间修改密钥的流程见 [配置详解的配置热重载](06-configuration.md#️-配置热重载)。

### AI 插件配置

`xiaoqing_chat`、Pendo AI 解析和其他模型调用统一使用 AI 注册表：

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

对应 API Key 位于 `config/secrets.json`：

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

[配置详解](06-configuration.md) 说明完整字段、模型 fallback、插件配置和安全边界。

---

## ⚙️ 3. 配置 OneBot

出站请求（HTTP Action 与主动 WebSocket）使用 `config/secrets.json` 顶层的 `onebot_token`，两种接入方式都适用：OneBot 启用 Bearer 鉴权时填写相同的 token；未启用时保持空字符串，有效 secrets 快照中的空字符串表示双方约定的匿名连接模式。

### 被动 Inbound

被动模式由 OneBot 向 XiaoQing 推送事件。
上报地址设置为 `http://127.0.0.1:12000/event`，并配置以下请求头：

```http
Authorization: Bearer replace-with-a-random-secret
Content-Type: application/json
```

XiaoQing 侧配置：

```json
{
  "enable_ws_client": false,
  "enable_inbound_server": true,
  "onebot_http_base": "http://127.0.0.1:11001",
  "inbound_http_base": "http://127.0.0.1:12000"
}
```

HTTP `/event` 与 WebSocket `/ws` 共享同一 `inbound_token`、会话排序和有界接纳队列。
启用任一 Inbound Listener 时，请设置非空 `inbound_token`。

同时开启 OneBot 的 HTTP API（NapCat 的 HTTP 服务），使其监听 `onebot_http_base` 指向的端口，回复通道的 token 使用 `onebot_token`。
标准上报收到 `{}` 确认，消息通过 action API 实际发送。

服务端使用 Bearer 认证，上报端需要支持自定义 `Authorization` 请求头。
OneBot 的 `secret`/`X-Signature` 是 HMAC 签名，只配置它会收到 401。
WebSocket 提供另一种接入方式。

开发验收客户端可发送 `X-XiaoQing-Response-Mode: actions`：响应正文是 `{"actions": [...]}`，由客户端负责执行其中的动作。
本地命令矩阵使用这种模式。

### 主动 WebSocket

主动模式由 XiaoQing 连接 OneBot：

```json
{
  "enable_ws_client": true,
  "enable_inbound_server": false,
  "onebot_ws_uri": "ws://127.0.0.1:11000/ws",
  "onebot_http_base": "http://127.0.0.1:11001"
}
```

### 网络边界

Inbound 默认绑定 loopback。
公网部署使用 Nginx 或 Caddy 终止 HTTPS/WSS，并把流量转发到 loopback。
受控跨容器网络可结合防火墙设置 `inbound_trusted_tls_proxy: true`。

---

## 🚀 4. 启动服务

先启动 OneBot 实现，再从项目根目录启动 XiaoQing：

```bash
python main.py
```

默认配置下，日志同时输出到控制台和 `logs/xiaoqing.log`。
成功启动的日志包含以下信息：

- `日志系统初始化完成` 一行，带生效的级别、日志目录和保留份数
- 配置 revision 发布完成
- 插件加载列表
- Inbound Server 或主动 WebSocket 状态
- Scheduler 启动状态
- Pendo Web 等插件内嵌服务状态

Windows 生产环境可使用受保护的启动链：

```text
scripts/run-bot.vbs
  → scripts/run-bot-monitor.ps1
  → scripts/run_process_with_rotating_logs.py
  → python main.py
```

该启动链从当前 `PATH` 调用 Python，并从 `config/config.json` 读取 NapCat 账号与可选 MKL threading 配置。
它把 Bot 的标准输出和标准错误分别写入 `logs/bot-monitor.log` 与 `logs/bot-monitor-error.log`。
生产配置在 `logging` 中设 `"console": false`，读到配置之后日志只写进 `logs/xiaoqing.log`。
这两个文件里留下的是：读到配置之前写到控制台的日志（`config.json` 无效、日志目录建不了时的诊断都在 `bot-monitor.log` 里），日志出口写不出去时的 `log.output_failed`（在 `bot-monitor-error.log` 里），以及直接打印到标准输出、标准错误的内容。

同步脚本、启动参数和部署目录的说明见 `scripts/` 中对应文件的注释与帮助输出。

Windows 生产环境重启流程：

1. 双击 `scripts/stop-bot.vbs`。
2. 等待监控器、Bot 与 NapCat 已停止的完成提示。
3. 双击 `scripts/run-bot.vbs` 启动新进程。
4. 在 `logs/xiaoqing.log` 里找到新的 `日志系统初始化完成` 一行，确认新进程已经启动。

停服入口使用仓库级互斥量和绝对命令路径识别当前部署，只收口该仓库的 PowerShell 监控器、Python 日志泵、`main.py` 与指定 NapCat 进程树。
重复双击返回同一完成结果。
监控器由提升权限的 SSH、计划任务或管理员终端启动时，停服入口在身份读取连续失败后显示一次 UAC。
提升后的进程重新完成全部身份校验再收口进程树。

---

## ✅ 5. 首次验证

用 `admin_user_ids` 中的 QQ 私聊小青，依次发送：

```text
/help
/plugins
/metrics
/help bot_core
/help pendo
/help xiaoqing_chat
```

随后验证核心插件：

```text
/xc 你好
/pendo
/pendo todo list
/arxiv
```

`/xc` 需要先按上文“AI 插件配置”配好模型和密钥，否则无法生成回复。
命令帮助来自 Manifest，显示当前加载版本的入口、参数、权限、场景和样例。

---

## ✅ 上线前验证

### 自动化门禁

```bash
python -m compileall -q core plugins tests
python -m pytest -n 2
python -m ruff check .
python scripts/format_code.py --check
python -m mypy core plugins
git diff --check
```

### 完整 UAT

```bash
python scripts/run_full_uat.py --plan-only
python scripts/run_full_uat.py
```

UAT 用当前环境的解释器启动真实 `python main.py --root <报告目录>/runtime`：运行目录里是按本机配置改写的测试配置和一份密钥副本，插件数据也落在那里，仓库里的 `config/` 不改动。按顺序执行以下阶段，最后优雅停机并删掉密钥副本。
运行期间的临时配置关闭插件定时任务（`enable_plugin_schedules=false`）、主动 HTTP 投递（`onebot_http_base` 置空）和默认通知群，测试服务不会调用真实账号或向生产群发送消息；`--include-external` 只控制命令矩阵里的外部场景。服务启动等待期间被中断时，runner 同样回收整棵测试服务进程树：

| 阶段 | 内容 |
|---|---|
| `ws-matrix` / `http-matrix` | 通过 WebSocket 与 HTTP Inbound 执行全部 Manifest 命令的正确样例、错误样例、权限和场景 |
| `core-pressure` | Core 并发、过载与恢复压测 |
| `chat-quality` | 真实模型聊天质量探针，需要 `--include-chat-quality` 显式开启，开启后排在 `core-pressure` 之后 |
| `compileall` / `ruff` / `format` / `mypy` | 编译检查、Ruff、格式检查与类型检查 |
| `pytest` | 全量测试 |
| `diff` | `git diff --check` |

报告位于 `test_reports/runs/project/full-uat-*/reports/FULL_UAT_REPORT.md`。
常用选项：

| 选项 | 作用 |
|---|---|
| `--plan-only` | 只输出计划，不启动服务 |
| `--phases ws-matrix,pytest` | 只执行指定阶段 |
| `--matrix-plugins <插件>` / `--matrix-codes <命令码前缀>` / `--matrix-kinds <类型>` | 命令矩阵定点复测 |
| `--include-external --scenario-fixtures <文件>` | 加入依赖外部服务的业务场景 |
| `--include-chat-quality` | 加入消耗模型额度的聊天质量阶段 |
| `--output <目录>` | 指定报告目录 |

UAT 被强制终止时，报告目录 `runtime/config/secrets.json` 里的密钥副本可能留下，手动删掉即可。

---

## 🩺 常见问题

### 启动后立即退出

1. 看控制台输出，Windows 生产启动链下是 `logs/bot-monitor.log`；读到配置之前日志只写控制台，`logs/xiaoqing.log` 里没有这几行。
2. `config.source.missing source=config`：运行目录下没有 `config/config.json`，按上文从 `.example` 复制一份。
3. `config.source.invalid source=config`：带 `error.lineno`、`error.colno` 时是 JSON 语法错误，按行列号修改；带 `field_errors` 时，后面每条 `config.field.invalid` 给出出错的字段路径 `field` 和错误类型 `error_type`。
4. 最后一行 `process.failed` 是退出的原因；它的 `error.at` 指向 `core/log.py` 时，检查运行目录下的 `logs/` 能否创建和写入。
5. Windows 生产启动链的监控器会按退避间隔反复重启 Bot，改好配置后等下一次重启，或按上文的重启流程手动重启。

事件含义见 [配置详解的启动时读不到有效配置](06-configuration.md#启动时读不到有效配置)。

### 服务消息响应排查

1. 确认 OneBot 与 XiaoQing 进程均处于运行状态。
2. 核对 Inbound URL 或主动 WebSocket URI。
3. 核对上报的 Authorization Bearer 请求头与 `inbound_token`，并核对回复通道的 `onebot_token`。
4. 在 `logs/xiaoqing.log` 中查找连接状态和 request ID；回复是 `操作失败：…` 时，按它带的 request ID 找到对应的 `public_error` 行和这一轮的其他日志。
5. 收到 secret 待确认通知时，核对字段路径并发送 `/reload`。
6. 日志同时出现 `config.source.invalid source=secrets status=inconsistent` 和 `ws.client.stopped` 时，检查 secrets 来源是否缺失、损坏，或与 `config.json` 同时发生了变化；然后停止服务，保存完整的两个配置文件，再重新启动，由启动读取确认新的凭据 revision。

### 群聊命令响应排查

1. 确认消息包含命令前缀或符合 Bot 名称门控。
2. 确认命令允许群聊场景。
3. 确认当前 QQ 身份符合管理员要求。
4. 通过 `/help <命令>` 查看场景与权限。

### 普通聊天回复较少

1. 确认 `plugins.smalltalk_provider` 指向目标插件。
2. 检查当前群静音状态。
3. 检查 `xiaoqing_chat` 的 attention、频率控制和行为规划日志。

### 端口绑定异常

1. 核对 `onebot_http_base`、`onebot_ws_uri`、`inbound_http_base` 和 Pendo Web 端口。
2. 确认每个监听地址由一个服务占用。
3. 调整配置后重新启动服务。

### Pendo Web 登录页持续出现

1. 执行 `/pendo web status`。
2. 执行 `/pendo web token` 获取 7 天兑换期登录码。
3. 在登录页兑换 Code，并允许浏览器保存 Cookie。
4. 查看 Pendo Web 日志中的 session 校验结果。

### AI 插件调用异常

1. 核对 `config.ai.providers`、`config.ai.models` 与插件 route 的引用。
2. 核对 `secrets.ai.providers.<provider>.api_key`。
3. 检查代理、网络、配额和 provider 状态。
4. 结合插件日志中的 route、profile 和 `public_error` 的 `reason_code`（模型服务的错误类别）定位请求。

---

## 🧭 下一步

- 生产参数与安全设置：[配置详解](06-configuration.md)
- 插件功能入口：[插件使用手册](09-plugins.md)
- 消息排障：[消息处理流程](08-message-flow.md)
