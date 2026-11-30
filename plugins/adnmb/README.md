# 🏝️ ADNMB A 岛浏览

在 QQ 里就能看 A 岛：浏览公开时间线，按板块翻帖子，用串号或回复号打开指定内容，还能匿名订阅想继续看的串。

先发送下面这条命令，打开时间线第一页：

```text
/adnmb -t
```

你会收到最多 10 个串。每个串依次显示串号、发帖人的饼干（A 岛的匿名 ID）、时间和正文，带图的串后面附图片。记下想看的串号，再发送 `/adnmb -c <串号>`，就能看到主帖和这一页的全部回复。

---

## 🔐 使用条件

- 命令支持群聊与私聊。
- 必需依赖为 `aiohttp`（核心依赖，随基础安装）和 Pillow（`python -m pip install -e ".[plugins]"`）。缺少必需依赖时插件不会加载，日志记录缺失的模块名。
- 运行小青的机器需要能访问 A 岛公开 API 与图片地址。

---

## ⌨️ 命令

触发词为 `/adnmb`、`/a岛` 和 `/岛`。

| 命令 | 功能 |
|---|---|
| `/adnmb -t [-p 页码]` | 时间线 |
| `/adnmb -f` | 板块列表 |
| `/adnmb -m <板块名> [-p 页码]` | 板块内容 |
| `/adnmb -c <串号> [-p 页码]` | 串与回复 |
| `/adnmb -r <回复号>` | 单条回复 |
| `/adnmb -h` | 插件帮助 |
| `/adnmb feed list [-p 页码]` | 匿名订阅列表 |
| `/adnmb feed add <串号>` | 订阅串 |
| `/adnmb feed del <串号>` | 取消订阅 |

`-m` 后面的板块名要和 `/adnmb -f` 列出的一致。时间线和板块列表每页最多显示 10 个串的主帖，订阅列表每页最多显示 10 条，页码默认从 1 开始。

浏览用选项。每个选项都有长选项（如 `--timeline`），选项顺序随意，一次只能做一个动作。订阅用 `feed` 子命令，中文写法是 `/adnmb 订阅 列表|添加|删除`。完整别名、参数边界和错误样例可通过 `/help adnmb` 查看。

---

## ⚙️ 配置与数据

你在 QQ 里订阅的串，只会出现在你自己的订阅列表里。插件用一个“种子”和你的 QQ 号算出匿名 UUID，A 岛按这个 UUID 保存订阅。每位 QQ 用户的 UUID 不同，互不可见。

种子可以写在 `config/secrets.json` 里，也可以省略：

```json
{
  "plugins": {
    "adnmb": {
      "uuid": "your-deployment-seed"
    }
  }
}
```

没写时，种子取插件图片缓存目录（`data/adnmb/images/`）的绝对路径。

> [!WARNING]
> 种子变了，每个人的匿名 UUID 也会跟着变，`feed list` 就读不到原来的订阅。没设置 `uuid` 时，移动数据目录就会改变种子。需要固定订阅身份时，请设置 `uuid`，之后不要改动它。

图片缓存在 `data/adnmb/images/`，最多 256 项、256 MiB，保留 7 天。插件只收 JPEG、PNG、GIF 和 WebP 图片，单张不超过 8 MiB、2000 万像素和 120 帧，下载限时 15 秒。图片超出限制、类型不对或下载失败时，你仍会收到文字，只是少了这张图。回复超过 3000 字时，Core 会拆成多条消息发出。

---

## 🔐 权限与边界

插件只能浏览公开内容和管理匿名订阅（Feed）。登录、发帖回复和饼干管理都已禁用。`feed add` 和 `feed del` 会在 A 岛 API 中修改你那个匿名 UUID 的订阅，并把 A 岛返回的结果告诉你，结果最多显示 512 个字符。

你让小青的 [任务代理](../xiaoqing_agent/README.md#定时任务) 定时运行这些命令时，到点不一定有人在场，所以处理方式取决于命令会不会改动数据：

| 命令 | 性质 | 定时任务到点时 |
|---|---|---|
| 各个浏览选项、`feed list` | `read` | 直接执行 |
| `feed add` | `write` | 先等本人点头 |
| `feed del` | `delete` | 先等本人点头 |

---

## 🩺 排障

1. 发送 `/adnmb -f`。能看到板块列表，说明可以连上 A 岛 API。
2. 发送 `/adnmb -t`。能看到帖子，说明时间线可以正常解析。
3. 收到 `操作失败：…` 时，用回复里的 request ID 查日志中的 `public_error`。它带失败类别 `category`、异常类型和出错位置，HTTP 错误另有状态码 `error.status`，不带异常消息。
4. 只有文字、缺少图片时，查日志中的 `image.download_rejected` 和 `image.download_failed`：
   - 图片下载或校验出错时，日志带异常类型和位置。
   - 图片源没有返回成功响应时，日志只带图片地址的指纹。
5. 检查 `data/adnmb/images/` 的写入权限。

---

## ✅ 开发验证

```bash
python -m pytest tests/plugins/adnmb/test_adnmb.py -q
python -m ruff check plugins/adnmb tests/plugins/adnmb/test_adnmb.py
```
