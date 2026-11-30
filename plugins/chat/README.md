# 💬 Chat

你在 Coze 上做好的智能体，也可以放进 QQ 里回答问题。配置好凭据后，发送：

```text
/chat 用三句话解释快速射电暴
```

小青会把问题交给你的 Coze 智能体，再把回答发回当前会话。每条 `/chat` 都从头开始，不会接着上一条聊。所有用户都能使用，每个人和整个小青各有每日额度。

`smalltalk` 插件也可以通过 `chat.reply` 使用同一个智能体回复普通闲聊。

---

## 🔐 使用条件

- 已创建并发布 Coze 智能体。
- 已取得 Coze 个人访问令牌和智能体 ID。
- Core 已加载 `plugins/chat/plugin.json`。
- 使用 `smalltalk` 时，它的插件 ID 必须在 `chat.reply` 服务的调用者白名单 `callers` 中。

---

## ⌨️ 命令

<!-- manifest-command-aliases:start -->
| 功能 | 推荐入口 | Manifest 等价别名 |
| --- | --- | --- |
| Coze 单轮对话 | `/chat` | `/gpt` `/ai` |
<!-- manifest-command-aliases:end -->

```text
/chat <问题>
/chat help
```

问题去除首尾空白后，长度范围为 1～2000 个字符。发送 `/chat help` 或 `/chat 帮助` 可查看本地帮助，不会访问 Coze，也不占额度。

---

## ⚙️ 配置与凭据

先在 `config/secrets.json` 中填写 Coze 凭据。需要代理时，把地址一并写上：

```json
{
  "plugins": {
    "chat": {
      "token": "pat_your-coze-api-token",
      "bot_id": "your-coze-bot-id",
      "proxy": ""
    }
  }
}
```

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `token` | 是 | Coze 个人访问令牌 |
| `bot_id` | 是 | 已发布智能体的 ID |
| `proxy` | 否 | `aiohttp` 代理地址，空字符串表示直连 |

三个字符串的首尾都不能有空白，每个最长 4096 个字符，也不能包含控制字符（换行等不可见字符）。

再按需要在 `config/config.json` 中设置每日额度：

```json
{
  "plugins": {
    "chat": {
      "daily_user_limit": 20,
      "daily_global_limit": 100
    }
  }
}
```

| 字段 | 默认值 | 限制谁 |
| --- | --- | --- |
| `daily_user_limit` | `20` | 每人每天的次数 |
| `daily_global_limit` | `100` | 整个小青每天的总次数 |

两个额度都可以省略，设置时必须是 `1`～`1000000` 的整数。每天何时重新计算次数，由 Core 的全局 `timezone` 配置决定。达到任一额度后，用户会收到 `❌ 今日 AI 对话额度已用完`。

---

## 🔄 调用与配额

一次提问按以下顺序处理：

1. 在访问 Coze 前先占用一次额度，避免多人同时提问时超过上限。
2. 创建一次新的 Coze 对话。
3. 反复查询状态，直到对话完成。
4. 读取消息，找到第一条非空的 `answer` 文本。
5. 拿到答案后确认扣除额度，再把答案交回会话。

第 2～4 步总共最多 30 秒。插件同时最多处理 2 次 Coze 调用，后面的请求会等待，等待时间不算在这 30 秒内。

如果创建对话后超时，或者任务被取消，插件会请求 Coze 停止未完成的对话。这一步最多再花 3 秒，失败也不会影响原来的超时提示。

遇到网络错误、协议错误、超时、任务取消或空答案时，占用的额度会退回。当天的次数保存在：

```text
data/chat/chat_quota.json
```

`smalltalk` 调用 `chat.reply` 时，会传入问题文本和带签名的调用者信息。后续使用的配置、额度和 Coze 流程与 `/chat` 相同。

---

## 🔐 数据与隐私

你的问题会发送给 Coze，由智能体处理。请求中的 `auto_save_history` 为 `true`，因为当前轮询流程需要先保存消息，再读取回答。即使每条 `/chat` 互不接续，Coze 仍会保存这一轮对话。

插件不直接发送 QQ 号。它把 `bot_id` 与调用者 ID 组合后计算 SHA-256 摘要，取前 32 位十六进制字符作为 Coze 用户标识。

日志只记录以下内容，不记录问题、答案、令牌、代理凭据、调用者标识和异常消息：

- 查询长度、状态和消息数量。
- Coze 返回的 HTTP 状态码和业务错误码。
- 异常的类型和位置。

所有请求都使用 Core 提供的 HTTP 会话。每次响应压缩时最多 2 MiB，解压后最多 4 MiB。Core 还会检查 JSON 结构和嵌套层数、MIME（响应声明的数据类型）、重定向和解压比例。响应超出限制或格式不对时，用户会收到 `❌ AI 对话失败，请稍后重试`。

---

## 🩺 排障

| 现象 | 检查项 |
| --- | --- |
| `❌ 配置错误: …` | 核对提示中的字段。凭据看 `token` 与 `bot_id` 的层级、拼写和内容，额度看两个整数是否在范围内 |
| `❌ 今日 AI 对话额度已用完` | 核对两项每日额度及 Core 的 `timezone` |
| `❌ 今日 AI 对话额度状态异常，请联系管理员` | 检查 `data/chat/chat_quota.json` 能否读写、内容是否损坏 |
| `❌ AI 对话失败，请稍后重试` | 检查 Coze 服务、代理连通性和运行日志中的 `coze.timeout`、`coze.request_failed`、`coze.http_error` 与 `coze.business_error` |
| `❌ 未能获取到有效回答` | 检查智能体是否返回了 `answer` 文本，以及日志中的 `answer.missing` |
| `smalltalk` 调用被拒绝 | 核对 `plugin.json` 的服务调用者白名单与调用签名 |

---

## ✅ 开发验证

在仓库根目录运行：

```bash
python -m ruff check plugins/chat tests/plugins/chat/test_chat.py
python -m mypy plugins/chat
python -m pytest -q tests/plugins/chat/test_chat.py \
  tests/plugins/contracts/test_public_error_redaction.py \
  tests/plugins/contracts/test_configured_http_clients.py \
  tests/plugins/contracts/test_plugin_resource_lifecycle.py
```
