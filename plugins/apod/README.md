# APOD 每日天文图

NASA 每天发布一张天文图片或一段视频，并附上天文学家写的说明。你不用打开网站，发一条命令就能看到当天的内容：

```text
/apod
```

图片日，小青会先发图片，再附上标题、说明、日期、署名和原网址。视频日的文字内容相同，图片换成视频链接，小青不下载视频。标题和说明保留 NASA 的英文原文。

每天的定时任务可以把结果推送到群里。当天是图片时，还能交给主动素材账本，让小青在聊天中分享。

---

## 使用条件

- 命令支持群聊与私聊。
- 必需依赖为 Beautiful Soup（`bs4`），随 `python -m pip install -e ".[plugins]"` 安装。缺少时插件不会加载，启动日志有一条 `plugin.load.failed`。
- 运行小青的机器需要能访问 NASA 的 APOD 页面和图片主机，主机清单见“配置与调度”。

---

## 命令

| 命令 | 功能 |
|---|---|
| `/apod` | 获取当前 APOD |
| `/apod help` | 插件帮助 |

`/每日一天文图` 等同于 `/apod`，`/apod 帮助` 等同于 `/apod help`。`/apod` 后面不带日期或关键词，其他参数会得到“未知命令”的提示。默认读取的页面是 NASA 当前的 APOD 页面 `https://science.nasa.gov/apod/`。

`/help apod` 只列出 `help` 子命令，`/apod` 本身的用法和错误样例用 `/help json apod` 查看。

---

## 配置与调度

只用 `/apod` 时不需要配置。下面三项都写在 `config/config.json`，按需要添加即可：

```json
{
  "plugins": {
    "apod": {
      "url": "https://science.nasa.gov/apod/",
      "allowed_hosts": [],
      "offer_scopes": []
    }
  }
}
```

| 字段 | 作用 |
|---|---|
| `url` | 要读取的页面，必须是 HTTPS 地址，默认是 NASA Science 的 APOD 首页 |
| `allowed_hosts` | 除内置主机外，还允许访问的可信主机 |
| `offer_scopes` | 收每日天文图的主动素材账本，默认 `[]`，不递 |

插件默认只访问三个内置主机：页面主机 `science.nasa.gov`、图片主机 `assets.science.nasa.gov` 和旧页面主机 `apod.nasa.gov`。`url` 指向其他主机时，要把这个主机加进 `allowed_hosts`，否则回复 `❌ APOD 网络安全检查失败，请检查 DNS、代理或 allowed_hosts 配置`。页面里的图片也只从内置主机和 `allowed_hosts` 下载，其他主机上的图片会被跳过。

### 推送到群

每日 13:30（按 `config.timezone` 计，默认 `Asia/Shanghai`），定时任务 `apod_daily` 会抓取当天内容。它使用 Core `broadcast` 模式，把同一份结果发到所有目标群。

目标群优先使用部署配置 `config.plugins.apod.schedules.apod_daily.group_ids`，没写时使用通道的 `default_group_ids`。请至少配置一个目标群，否则推送没有地方可发。

```json
{
  "plugins": {
    "apod": {
      "schedules": {
        "apod_daily": {"group_ids": ["qq:987654321"]}
      }
    }
  }
}
```

### 递给主动素材账本

想让小青在聊天时提起当天的图，就在 `offer_scopes` 里列出账本：`u-2-qq-gezdg` 表示一个人，`g-2-qq-gq2tm` 表示一个群。这项设置只写在本机配置里。

定时任务取得图片后，照常推送到群，同时向每本账递一条素材。视频日不递。素材内容如下：

| 字段 | 值 |
|---|---|
| `kind` | `apod` |
| `title` | `NASA 每日天文图：<作品标题>` |
| `dedupe_key` | `apod:<图片缓存名>`：缓存名按图片地址算，同一张图只递一次 |
| `detail` | 说明、日期、署名和原网址，至多 2000 字 |
| `media` | `{"path": 本地缓存图路径, "caption": 作品标题}` |
| `tags` | `["astronomy", "apod"]` |
| `expires_at` | 递出后 24 小时 |

定时任务每天只跑一次，所以每本账每天至多收一条。手动发送 `/apod` 不会递素材。账本关着、没装 `xiaoqing_companion` 或这次没答复时，群推送照旧，这条素材也不补递。

---

## 页面解析

这一节供你在 NASA 改版后核对解析规则。

| 内容 | 从哪里读取 |
|---|---|
| 页面主体 | `.hds-media-detail-hero` |
| 作品标题 | 主体内的 `h1` 或 `h2` |
| 说明 | `.media-detail-hero__description` |
| 日期和署名 | `.media-detail-hero__meta-table` |
| 图片或视频 | `.media-detail-hero__media` 内的图片、`iframe` 和 `video` |

插件会删掉说明末尾的投稿公告、迁移公告和次日预告。媒体区同时有视频和海报图时，优先显示视频链接。`video` 内另有实际媒体地址时，使用这个地址。

网页常为同一张图片准备多种尺寸，并写在 `srcset` 里。插件先选宽度不超过 1600 像素的最大一张，选不到时依次尝试 `src` 和 `data-src`。

页面是 `center` 布局时，标题取其中的粗体，说明取以 Explanation 开头的段落。

---

## 数据与网络边界

图片缓存在 `data/apod/images/`，最多 90 项、128 MiB，保留 120 天。插件用图片请求 URL 的 SHA-256 摘要给文件命名，并按图片内容确定扩展名。

页面与图片只通过 HTTPS 下载。页面不超过 2 MiB，限时 15 秒；图片只收 JPEG、PNG、GIF 和 WebP，单张不超过 12 MiB、4000 万像素和 120 帧，限时 20 秒。图片下载失败或未通过检查时，你仍会收到标题、说明和图片链接。

网页可能把请求转到另一个地址。每次重定向时，插件都会重新检查 DNS 与 `allowed_hosts`，并按以下规则连接：

- Clash 这类透明代理会把域名解析成保留的 fake-IP 地址。请求从上述三个 NASA 内置主机之一开始时，这个起始主机可以使用 fake-IP，其他非公网地址都会被拒绝。
- 重定向换到另一个主机，或请求从管理员增加的主机开始时，该主机必须能通过 DNS 解析到公网地址。
- 连接时直接使用刚检查过的解析地址，并验证 TLS 证书与主机名，避免检查后连到其他主机。

---

## 排障

先发送 `/apod`，再按收到的提示检查：

| 回复 | 原因与处理 |
|---|---|
| `❌ 获取失败: 网络错误` | 页面没有返回成功的网页响应，日志里是 `page.fetch_failed` |
| `❌ APOD 网络安全检查失败，请检查 DNS、代理或 allowed_hosts 配置` | DNS、`allowed_hosts` 或重定向没通过检查，日志里是 `request.unsafe_url` |
| `⚠️ 图片暂时下载失败，可稍后重试或直接查看：…` | 查看 `image.download_failed` 的异常类型，区分图片下载、MIME（响应声明的文件类型）或解码失败，并核对 `allowed_hosts` 与最终媒体主机 |
| `今天的 APOD 内容格式不支持，请直接访问: …` | 打开回复里的网页，再核对上面的页面解析规则 |
| `APOD 媒体暂时无法解析` | 核对网页里的媒体区域 |
| `操作失败：…` | 用回复里的 request ID 查日志中的 `public_error` |

以上专用日志事件不记 URL 和 HTTP 状态码。还需要检查 `data/apod/` 写入权限与缓存容量。

---

## 开发验证

```bash
python -m pytest tests/plugins/apod/test_apod.py -q
python -m ruff check plugins/apod tests/plugins/apod/test_apod.py
```
