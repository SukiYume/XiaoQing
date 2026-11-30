# 🧮 Wolfram|Alpha

需要算积分、换算单位，或查询物理、化学和公开数据时，可以在 QQ 中直接问 Wolfram|Alpha。填好 App ID 后，先试一个简单问题：

```text
/alpha 1+1
```

小青会把问题发送给 Wolfram|Alpha，再把结果发回当前私聊或群聊：

```text
🔢 1+1

2
```

想看解题步骤，可以发送 `/alpha --mode=step integrate x^2`。命令面向所有用户。

---

## ⌨️ 命令

```text
/alpha 1+1
/wa sin(pi/4)
/alpha --mode=step integrate x^2
/alpha --mode=complete population of China
/alpha help
```

触发词为 `/alpha`、`/wolfram`、`/wa` 和 `/计算`。

| 模式 | 会得到什么 |
| --- | --- |
| `simple` | 简短文字答案，默认使用 |
| `step` | 从 XML 响应中读取的步骤解答 |
| `complete` | 从 JSON 响应的 Result pod（结果区域）中读取的答案 |
| `cp` | `complete` 的简写 |

把 `--mode=<值>` 写在问题前面。省略时使用 `simple`。如果问题里有 `step` 或 `cp`，但没有写 `--mode=`，它们仍是问题的一部分。

问题最多 500 个字符，不能包含控制字符（不会正常显示的字符）。发送 `/alpha`，或在后面写 `help`、`帮助`、`-h`、`--help`，都可以查看帮助。

---

## ⚙️ App ID

先在 Wolfram|Alpha 的开发者门户申请 App ID，再写入 `config/secrets.json`：

```json
{
  "plugins": {
    "wolframalpha": {
      "appid": "YOUR-WOLFRAM-APPID"
    }
  }
}
```

App ID 为 1～128 个字母、数字、连字符或下划线。没有填写或格式不对时，命令会告诉你应在哪里设置。App ID 不会出现在公开配置、聊天回复和日志里。

---

## 🌐 请求流程

插件会把问题和 App ID 发送给 Wolfram|Alpha。不同模式使用不同的固定地址：

| 模式 | 请求地址 |
| --- | --- |
| `simple` | `https://api.wolframalpha.com/v1/result` |
| `step`、`complete` | `https://api.wolframalpha.com/v2/query` |

三种模式都使用 GET 请求，只向 `api.wolframalpha.com` 查询。每次请求最多 30 秒，其中连接最多等 10 秒，等待数据最多 25 秒。整个插件最多同时发送 2 个请求，后面的请求会等待，等待时间不算在 30 秒内。

日志不记录请求 URL、参数和问题。上游失败时，日志记录查询模式。有 HTTP 状态码或异常时，还会记录状态码或异常类型。意外错误会回复 `操作失败：…`，日志里对应一条 `public_error`，包含失败类别、异常类型和出错位置，不含异常消息。

---

## 🔐 响应边界

以下限制避免过大的响应占满资源，也让结果适合在 QQ 中阅读：

| 项目 | 上限 |
| --- | ---: |
| 传输和解压后的响应 | 各 1 MiB |
| XML/JSON | 限制嵌套深度、节点和文字长度，XML 还限制属性数量与长度 |
| 结果项 | 最多 20 个 |
| API 文字 | 最多 2400 个字符 |
| 查询 | 最多 500 个字符 |

API 文字超过 2400 个字符时会截断，末尾显示省略号。加上标题和问题后，仍能放进一条 3000 个字符的 QQ 消息。

请求出错时，小青会按情况提示：

| 情况 | 你会看到什么 |
| --- | --- |
| HTTP 请求失败 | `❌ 查询失败（HTTP …）` |
| 连接或等待响应头超时 | `❌ 查询超时，请稍后重试` |
| 连接时发生网络错误 | `❌ 网络错误，请稍后重试` |
| 响应类型、编码或格式不对 | `❌ 服务返回格式异常，请稍后重试` |
| 响应太大、读取内容时中断或超时，以及其他意外错误 | `操作失败：…`，包含原因和 request ID |

`complete` 模式收到 JSON 后，如果找不到预期的结果列表，会回复 `结果解析失败`。没有可显示的答案时，`simple` 和 `complete` 会显示 `未找到结果`，`step` 会显示 `未找到步骤解答`。

---

## 🩺 排障

| 现象 | 检查项 |
| --- | --- |
| `❌ Wolfram\|Alpha 未配置有效 appid…` | 核对 App ID 的层级和允许字符 |
| `❌ 查询失败（HTTP …）` | 核对 App ID，换一种问法，或检查 Wolfram\|Alpha 服务 |
| `未找到结果` 或 `未找到步骤解答` | 换用 `complete` 模式，或换一种问法 |
| `❌ 查询超时，请稍后重试` 或 `❌ 网络错误，请稍后重试` | 检查 Wolfram\|Alpha 服务和网络连接 |
| `❌ 服务返回格式异常，请稍后重试` 或 `结果解析失败` | 检查官方接口结构是否变化 |
| `操作失败：…` | 用 request ID 查日志中的原因，并检查响应大小和网络连接 |
| 结果末尾显示省略号 | 缩小查询范围，或拆成多个问题 |

---

## ✅ 开发验证

在仓库根目录运行：

```bash
python -m pytest -q tests/plugins/wolframalpha/test_wolframalpha.py
python -m ruff check plugins/wolframalpha tests/plugins/wolframalpha/test_wolframalpha.py
python -m mypy plugins/wolframalpha
```
