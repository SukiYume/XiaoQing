# ✅ 影视飓风远端签到

插件可以每天自动完成影视飓风签到，省去手动打开页面的步骤。配置好账号凭据后，Bot 管理员可以先手动试一次：

```text
/signin yingshi
```

签到成功时，小青会回复 `✅ 影视签到`，再显示签到说明、累计次数和本次奖励。失败时，它会显示有赞返回的原因，或用 `操作失败：…` 说明请求为什么失败。

插件使用部署者提供的同一组有赞／影视飓风凭据。无论由哪位管理员触发，都会给这个账号签到，不会给发送命令的 QQ 用户签到。只有 Bot 管理员可以执行命令。

---

## ⌨️ 命令与调度

```text
/signin yingshi
/签到 yingshi
/signin y
/signin help
```

`yingshi`、`yingshijufeng` 和 `y` 都会给配置的账号签到。后面不写内容，或使用 `help`、`帮助`、`?` 时显示帮助。

每天 00:30 会自动签到一次，时间按 `config.timezone`（默认 `Asia/Shanghai`）计。成功或失败的结果都会以 Core `broadcast` 模式发到所有目标群。

目标群由 `config/config.json` 的 `plugins.signin.schedules.yingshi.group_ids` 指定，没写时使用全局 `default_group_ids`。

插件的并发模式是 `sequential`，所以手动和自动签到会按调用顺序一个接一个完成，不会同时使用同一组凭据。

---

## ⚙️ 凭据配置

请把账号凭据写在 `config/secrets.json` 中：

```json
{
  "plugins": {
    "signin": {
      "yingshijufeng": {
        "app_id": "...",
        "kdt_id": "...",
        "access_token": "...",
        "sid": "..."
      }
    }
  }
}
```

四项都要填写，可以是非空字符串或整数。少填一项、类型不对或只有空白时，签到会回复 `❌ 影视签到未配置`。凭据不会出现在聊天消息、公开配置和日志里。

---

## 🔄 远端流程

插件只访问 `https://h5.youzan.com`，按以下步骤签到：

1. 查询当前签到 ID。
2. 使用这个 ID 提交签到。
3. 读取签到说明、累计次数和奖励。
4. 把结果发给你，最多列出 20 条有效奖励。

访问令牌 `access_token` 放在 `Authorization` 请求头中。每次请求最多 20 秒。下载的响应不超过 512 KiB，解压后不超过 1 MiB。

Core 还会检查 HTTP 状态、MIME（响应声明的数据类型）、压缩比例，以及 JSON 的嵌套层数和节点数。请求出错或响应不符合要求时，小青会回复 `操作失败：…`，其中有原因、异常类型、可用的出错位置和 request ID。

有赞正常返回但拒绝操作时，小青会显示它给出的原因。展示前会检查文字类型、去掉控制字符，每项最多保留 256 个字符。

> [!WARNING]
> 自动签到会使用你的第三方账号。请确认账号授权和自动签到方式符合有赞与影视飓风的服务条款。使用范围由部署者负责。

---

## 🩺 排障

| 现象 | 检查项 |
| --- | --- |
| `❌ 影视签到未配置` | 核对四个字段是否填写、类型是否正确，以及 JSON 层级 |
| 远端返回认证错误 | 更新 `access_token`、`sid` 和账号授权 |
| 定时任务没有正常执行 | 核对调度器时区、00:30 日志和网络连接，也检查目标群配置 |
| `❌ 影视签到` 后显示 `签到响应格式异常`，或响应检查时出现 `操作失败：…` | 检查有赞接口是否变化。有 request ID 时，查日志中的错误类别和异常类型 |

---

## ✅ 开发验证

在仓库根目录运行：

```bash
python -m ruff check plugins/signin tests/plugins/signin/test_signin.py
python -m mypy plugins/signin
python -m pytest -q tests/plugins/signin/test_signin.py -n 2
```
