# 📡 CHIME/FRB

关注重复快速射电暴（FRB）时，`/chime` 能从 CHIME/FRB 目录中查询某个源的最近观测。定时任务还会每天检查两次，有新的重复源或脉冲就通知群里。

例如，查询 FRB 20180916B：

```text
/chime FRB20180916B
```

小青会告诉你源名（FRB）、最近一次观测时间（Time）、色散量（DM）、坐标（RA、DEC）和信噪比（SNR）。目录没有提供的数值显示为 `N/A`。

---

## 🔐 使用条件

- 命令支持群聊与私聊，无需额外 Python 依赖。
- 运行小青的机器需要能访问 `catalog.chime-frb.ca`。
- 定时通知需要至少一个目标群，配置方式见“定时通知”。

---

## ⌨️ 命令

<!-- manifest-command-aliases:start -->
| 功能 | 推荐入口 | Manifest 等价别名 |
| --- | --- | --- |
| 查询与检查重复暴 | `/chime` | `/frb` |
<!-- manifest-command-aliases:end -->

| 用法 | 结果 |
| --- | --- |
| `/chime` | 预览上次成功通知以来的目录更新 |
| `/chime list` | 按观测时间列出最近更新的 5 个 FRB |
| `/chime FRB20180916B` | 查询指定 FRB 的时间、DM、RA、DEC 和 SNR |
| `/chime help` | 显示本地帮助 |

每次只写一个子命令或一个规范 FRB 名称，不要把多个名称连在一起。`列表` 和 `帮助` 分别是 `list` 和 `help` 的中文别名。

`/chime` 会把当前目录和本地通知记录比较，新重复源和新脉冲各显示最多 5 个，并说明还有多少个没有显示。没有变化时，它会显示目录中最新的一次观测，以及当前追踪的重复暴数量。预览不会修改通知记录，所以不影响之后的定时通知。

手动查询会把下载的目录缓存 5 分钟。刚启动、还没有缓存时，如果几个人同时查询，插件只下载一次，大家共用结果。

---

## ⏰ 定时通知

插件清单（`plugin.json`）让 `scheduled_check` 在每天 09:00 和 21:00（按 `config.timezone` 计，默认 `Asia/Shanghai`）运行。任务使用 Core `targeted` 模式，由插件逐群发送并记录结果。

目标群优先使用部署配置 `config.plugins.chime.schedules.chime_check.group_ids`，没写时使用 `default_group_ids`。请配置至少一个目标群，否则通知没有地方可发。

### 每次检查怎么做

插件把每个 FRB 最近一次已确认通知的时间保存在 `chime_history.json`，作为下次比较的起点，也就是“通知基线”。有通知要发时，再用 `chime_delivery.json` 记录每个群的进度：

1. 插件先读取 `chime_delivery.json`。有待办通知时，只继续发送这条通知，本次不下载目录。
2. 没有待办通知时，插件下载最新目录并检查内容，不使用手动查询的 5 分钟缓存。
3. 插件找出相对通知基线新增的重复源和脉冲。有更新时，先保存待办通知。
4. 插件按目标群逐个发送，每有一个群得到结论就立刻保存进度。保存时，它会先写好完整的临时文件，再替换旧文件。
5. 所有目标都有结论后，插件先更新 `chime_history.json`，再清理待办通知。

新部署还没有通知基线时，目录中的所有有效重复源都算新增。预览和第一次通知仍最多列出 5 个，并显示剩余数量。

### 怎样算有结论

| 发送结果 | 怎么处理 |
| --- | --- |
| 明确送达 | 这个群已完成 |
| OneBot 已接收，但没有回执 | 结果未知，也算完成 |
| 明确失败 | 保留待办，下次定时检查再发 |

这里使用 at-most-once 规则：没有回执时不重发。这样能避免重复公告，代价是这类目标可能没收到消息。

> [!NOTE]
> 进程重启后，插件会从已保存的位置继续发送。不过，如果消息刚发成功就断电，而本地还没来得及保存结果，这个群仍可能再次收到同一条通知。

---

## 💾 数据来源

运行时目录接口：

```text
https://catalog.chime-frb.ca/repeaters
```

这个接口由 CHIME/FRB 官方维护，手动查询和定时通知都依赖它。官方服务不可用时，这两项功能也无法取得新数据。

域名解析、TLS 证书检查或请求失败时，插件会继续要求证书检查通过，也不会改动通知基线。手动查询会回复 `❌ 无法获取 CHIME FRB 数据，请稍后重试`，定时检查只写日志。接口恢复后，插件会从原来的基线继续比较。

[官方公共数据页](https://www.chime-frb.ca/repeaters)提供已发表目录的归档。每份固定归档只更新到明确的截止日期，不能替代实时目录。

发布数据集可从以下官方入口获取：

- [CHIME/FRB Catalog](https://www.chime-frb.ca/catalog)
- [CHIME/FRB Open Data](https://chime-frb-open-data.github.io/)

---

## 💾 本地状态

| 文件 | 内容 |
| --- | --- |
| `data/chime/chime_history.json` | 每个 FRB 最近一次已确认通知的时间戳 |
| `data/chime/chime_delivery.json` | 待办通知、目标群和逐目标确认状态 |

插件每次读取都会检查两个文件的结构、记录数量、名称和时间戳。目录异常、状态文件异常、明确发送失败或目标列表为空时，现有通知基线都不变。你修好问题后，下一次检查会从原来的位置继续。

> [!WARNING]
> `chime_history.json` 损坏时，不要直接删除。文件缺失会被当成还没有通知基线，目录里的所有源都会再次算作新增。请先从备份恢复，或确认要使用的基线后再重建。

---

## 🔐 输入与网络边界

查询指定 FRB 时，名称以 `FRB` 开头，后面跟 1～60 个字母、数字、`.`、`+` 或 `-`，大小写都可以。命令参数最多 128 个字符。

每次目录请求限时 30 秒。下载内容最多 4 MiB，解压后最多 8 MiB，还要通过 JSON 结构和类型检查。请求失败或响应超限时，手动查询会回复获取失败。目录超过 5000 条、统一大小写后有重名，或没有有效记录时，手动查询会回复 `❌ 未能解析到有效的 FRB 数据`，定时检查不会更新基线。

日志记录条目数、HTTP 状态码、原因码和异常类型，不记 FRB 名称和目录内容。

---

## 🩺 排障

| 现象 | 检查项 |
| --- | --- |
| `❌ 无法获取 CHIME FRB 数据，请稍后重试` | 检查远端接口、网络连接和运行日志 |
| `❌ 未能解析到有效的 FRB 数据` | 检查运行日志中的 `catalog.rejected`，并核对远端目录内容 |
| 定时消息持续待办 | 检查目标群配置、发送权限与 `chime_delivery.json` |
| 状态文件校验失败 | 从备份恢复对应 JSON，或由维护者确认基线后重建 |
| `❌ 未找到 FRB「…」` | 核对 FRB 名称，并确认目录是否已经更新 |

---

## ✅ 开发验证

在仓库根目录运行：

```bash
python -m ruff check plugins/chime tests/plugins/chime/test_chime.py
python -m mypy plugins/chime
python -m pytest -q tests/plugins/chime/test_chime.py \
  tests/plugins/contracts/test_durable_plugin_notifications.py \
  tests/plugins/contracts/test_fixed_origin_http_clients.py
```
