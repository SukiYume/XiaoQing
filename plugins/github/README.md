# 🐙 GitHub Trending

想知道最近有哪些热门开源项目，不用自己翻榜单。发送：

```text
/github
```

小青会从 [GitHub Trending](https://github.com/trending) 取得每日榜单，按顺序列出项目名、编程语言、星数、简介和链接。想看一周或一个月的趋势，就发送 `/github weekly` 或 `/github monthly`。

插件每天还会自动推送一次榜单。你也可以按关键词选出感兴趣的项目，把它们交给主动素材账本，让小青在聊天中分享。

---

## 🔐 使用条件

- 命令支持群聊与私聊。
- 必需依赖为 `beautifulsoup4`（模块名 `bs4`），随 `python -m pip install -e ".[plugins]"` 安装。缺少时插件不会加载，日志记录缺失的模块名。
- 运行小青的机器需要能访问 `https://github.com`，也可以通过代理访问，见“可选代理”。
- 定时推送需要至少一个目标群，配置方式见“定时任务与历史”。

---

## ⌨️ 命令

<!-- manifest-command-aliases:start -->
| 功能 | 推荐入口 | Manifest 等价别名 |
| --- | --- | --- |
| GitHub Trending | `/github` | `/gh` `/trending` |
<!-- manifest-command-aliases:end -->

| 用法 | 说明 |
| --- | --- |
| `/github` | 查看每日趋势 |
| `/github daily` | 查看每日趋势 |
| `/github weekly` | 查看每周趋势 |
| `/github monthly` | 查看每月趋势 |
| `/github help` | 显示本地帮助 |

`h` 和 `帮助` 是 `help` 的别名。每次只能写一个时间范围，全部参数最多 64 个字符。

---

## 📌 抓取与输出

小青最多显示 10 个项目，并保证每个项目的信息完整。如果下一个项目会让消息超过 3000 个字符，就不再继续添加。有近期新增星数时显示近期数据，没有时显示总星数。

插件读取 GitHub 官方网页，并有以下限制：

- 没有代理时，只连接 `https://github.com`。域名和实际地址检查通过后才下载，重定向也要留在允许的主机上。
- 使用代理时，重定向必须留在 `https://github.com`。
- 每次请求最多 15 秒。页面下载和解压后各不超过 2 MiB，还会检查 MIME（响应声明的文件类型）和压缩比例。
- 文本编码只接受 UTF-8 与 ASCII。
- 一次最多解析页面上的 50 个项目（`article.Box-row` 节点），重复项目只保留一个。
- 项目链接必须是 `/<owner>/<repo>` 这种两段路径。
- 描述最多 240 个字符，语言最多 64 个字符。插件会整理空白和数字，并去掉控制字符。

抓取失败时，提示取决于是否使用代理：

- 直连时，HTTP 状态或内容类型不对，小青回复 `❌ GitHub 返回了无效响应`。
- 使用代理时，HTTP 状态不对，小青回复 `❌ HTTP <状态码>`。内容类型不对时回复 `操作失败：…`。
- 两种方式遇到超时、网络错误、响应超限或编码不对时，都会回复 `操作失败：…`。

---

## ⏰ 定时任务与历史

每天 08:30（按 `config.timezone` 计，默认 `Asia/Shanghai`），Manifest（插件清单 `plugin.json`）会运行 `scheduled`，任务 ID 是 `daily`。任务使用 Core `broadcast` 模式，把同一份每日榜单发给所有目标群。

目标群优先使用部署配置 `config.plugins.github.schedules.daily.group_ids`，没写时使用 `default_group_ids`。请至少配置一个目标群，否则推送没有地方可发。

这个推送任务和手动命令每次取得榜单后，会先保存下面两个文件，再返回结果。`<range>` 为 `daily`、`weekly` 或 `monthly`：

```text
data/github/trending_<range>_latest.json
data/github/history/trending_<range>_<YYYY-MM-DD>.json
```

| 文件 | 用途 |
| --- | --- |
| `trending_<range>_latest.json` | 最近一次榜单 |
| `history/trending_<range>_<YYYY-MM-DD>.json` | 指定日期最近一次保存的榜单 |

每个时间范围最多保留 90 份常规历史文件。同一进程写入和清理时会依次执行，避免互相覆盖。每个文件先完整写入临时位置，再替换旧文件。无法保存时，本次命令会回复 `操作失败：…`，不返回未保存的榜单。

---

## 💬 主动素材

想让小青在聊天时提起你感兴趣的项目，可以配置主动素材账本。定时任务 `github_offers` 每天 09:30 抓取一次每日榜单。它按榜单的热度顺序，查找名称、描述或语言中出现关键词的项目，再选出前两个。

这个任务使用 `silent` 模式，不直接发送 QQ 消息。只有列在部署配置 `plugins.github.offer_scopes` 中的账本会收到素材。没列出账本，或没装 `xiaoqing_companion` 时，插件不会抓取榜单。仓库示例默认使用空列表 `[]`。

```json
{
  "plugins": {
    "github": {
      "offer_scopes": [
        "u123456789"
      ],
      "offer_keywords": [
        "ai",
        "llm",
        "agent",
        "python"
      ]
    }
  }
}
```

在 `offer_scopes` 中，`u<QQ号>` 表示一个人，`g<群号>` 表示一个群。

`offer_keywords` 省略时，默认查找 `ai`、`llm`、`agent`、`python`。填写这项配置后，就只使用你写的关键词。匹配规则如下：

- 匹配整个词，不分大小写。比如 `ai` 不匹配 `aims`。
- 词尾多一个 `s` 也算匹配。比如 `agent` 能找到 `agents`。
- 超过 24 个字的关键词不会使用。

每个选中的项目会递出一条素材：

| 字段 | 值 |
|---|---|
| `kind` | `trending` |
| `title` | `GitHub 热门项目 <owner>/<repo>` |
| `dedupe_key` | `trending:<owner>/<repo>`：连着几天上榜也只递一次，30 天内说过的不再说 |
| `detail` | 日期、仓库名、语言、描述、今日新增星数（页面没有时是总星数）和链接 |
| `source_ref` | 仓库链接 |
| `tags` | `github` 加上命中的关键词，至多 5 个 |
| `expires_at` | 递出后 24 小时 |

这次抓取只用来挑项目，不写历史快照。抓取发生异常时记录 `public_error`。直连时只是没有收到可用的 HTML 响应，不会产生这条日志。无论哪种情况，都不会向账本递素材。

账本关着或这次没答复时，不会影响其他功能，也不会补递这条素材。

---

## 📌 可选代理

无法直接访问 GitHub 时，可以使用 HTTP 或 HTTPS 代理。代理地址可能包含账号密码，所以写在 `config/secrets.json` 中：

```json
{
  "plugins": {
    "github": {
      "proxy": "http://proxy.example.com:8080"
    }
  }
}
```

这是插件唯一的私密配置项，可以省略。代理地址必须是完整的 HTTP 或 HTTPS URL，不要加路径、查询参数或片段。格式不对时，命令会提示 GitHub 代理配置无效。日志不记录代理账号密码。

> [!WARNING]
> 使用代理后，GitHub 的域名由代理解析。请只使用你信任的代理。

---

## ⏰ 生命周期

每次手动命令和榜单推送都会重新抓取、解析并保存，不使用之前的榜单。`github_offers` 也会重新抓取，但只挑选项目并递给账本，不保存榜单。

没有代理时，插件使用 Core 的安全公网抓取器，它会在连接前检查地址。使用代理时，插件复用 Core 管理的 HTTP 会话。除历史文件外，插件只在处理当前任务时保留所需的数据，递素材也不另外保存状态。

---

## 🩺 排障

| 现象 | 检查项 |
| --- | --- |
| `❌ GitHub 返回了无效响应`、`❌ HTTP …` 或抓取时出现 `操作失败：…` | 检查 GitHub 连通性、代理配置，有 request ID 时查日志 |
| 提示 GitHub 代理配置或 URL 无效 | 检查代理协议、主机、端口和地址格式，不要加路径 |
| `❌ 未找到趋势项目` | 检查 Trending 页面结构与 `article.Box-row` 解析规则 |
| 保存榜单时出现 `操作失败：…` | 检查 `data/github/` 权限和磁盘空间 |
| `未知时间范围；请使用 daily、weekly 或 monthly` | 使用 `daily`、`weekly` 或 `monthly` |

---

## ✅ 开发验证

在仓库根目录运行：

```bash
python -m pytest -q tests/plugins/github/test_github.py
python -m ruff check plugins/github
python -m mypy plugins/github
```
