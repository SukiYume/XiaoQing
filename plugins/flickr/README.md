# 📷 Flickr 公共摄影插件

想找一张好照片，或按主题慢慢翻看摄影作品，不用离开 QQ。把 Flickr API Key 配置好后，直接发送：

```text
/flickr
```

小青会先发送今日精选中的第一张照片，再附上标题、作者、许可和原图页。有拍摄日期和标签时也会显示。想看下一张，就发送 `/flickr more`。你还可以搜索公开照片，或浏览摄影师作品和相册。

---

## ✨ 功能概览

插件通过 Flickr 官方 REST API 读取公开照片。每次搜索或浏览后，小青会记住你看到哪里，保留 15 分钟。你可以用 `/flickr more` 继续。

| 能力 | 说明 |
| --- | --- |
| 今日精选 | 读取 Flickr Interestingness（趣味度精选）列表。请求不指定日期，由 Flickr 返回当前列表 |
| 公共搜索 | 按文字、标签、排序、许可和拍摄日期筛选 |
| Commons | 限定 Flickr Commons 公共典藏来源 |
| 用户浏览 | 通过用户名、NSID（Flickr 用户 ID）或个人页 URL 查找公开照片 |
| 相册浏览 | 读取公开相册中的照片 |
| 连续浏览 | 在同一个私聊或群里继续查看自己的结果，每次 1～5 张 |
| 照片详情 | 展示标题、作者、许可、日期、标签、描述与原图页 |

搜索默认使用 `license=any`，包含 Flickr 上全部公开许可类型，例如 All Rights Reserved、Creative Commons、公共领域标记和政府作品。每条回复都会显示对应许可。

> [!WARNING]
> 能查看照片，不表示你可以转载、修改或商用。使用图片前，请打开 Flickr 原图页，遵守作者和页面标明的条件。`any` 会显示保留全部权利的作品；`cc` 和 `public-domain` 只是筛选条件，也不能代替检查。

---

## 🔐 使用条件

1. 安装常用插件依赖：

   ```bash
   python -m pip install -e ".[plugins]"
   ```

   其中 Pillow 是必需依赖。缺少时插件不会加载，日志记录缺失的模块名。

2. 在 [Flickr App Garden](https://www.flickr.com/services/apps/create/apply/) 创建非商业 API Key。申请页会根据账号方案告诉你是否符合条件。

3. 启动小青前，将 Key 写入 `config/secrets.json`：

   ```json
   {
     "plugins": {
       "flickr": {
         "api_key": "your-flickr-api-key"
       }
     }
   }
   ```

`api_key` 是私密信息。仓库中的 `config/secrets.json.example` 只放占位值，真实 Key 只留在部署机器上。

小青已经在运行，且 secrets 中已有这个路径时，Bot 管理员也可以在私聊中更新：

```text
/set_secret plugins.flickr.api_key <你的 API Key>
```

Key 会留在 QQ 聊天记录中，发送前请查看 [Bot Core 的 Secret 管理](../bot_core/README.md#️-secret-管理)。运行中需要新增这个路径时，也按那里的步骤操作。

---

## ⌨️ 命令

除 `/flickr` 外，也可以用触发词 `/flicker` 和 `/弗里克`。

| 子命令 | 中文或其他别名 |
| --- | --- |
| `search` | `搜索` |
| `commons` | `典藏`、`公共典藏` |
| `user` | `作者`、`用户` |
| `album` | `相册` |
| `more` | `更多`、`下一张` |
| `info` | `详情`、`信息` |
| `help` | `帮助`、`?` |

完整参数与错误样例可通过 `/help flickr` 查看。

### 今日精选

```text
/flickr
/flicker
/弗里克
```

三条命令都会显示今日精选的第一张照片。之后用 `/flickr more` 翻看同一个列表。

### 搜索公开照片

例如，搜索极光：

```text
/flickr search aurora
```

要缩小范围，可以按趣味度排序，或限定标签、许可和拍摄日期：

```text
/flickr search Milky Way --sort interesting
/flickr search --tags nebula,telescope --license cc
/flickr search eclipse --date 2026-08
/flickr 搜索 星云 --license any
```

| 选项 | 值 | 默认值 | 含义 |
| --- | --- | --- | --- |
| `--tags` | 用逗号隔开的标签 | 空 | 照片需要包含所有标签 |
| `--sort` | `relevance`、`interesting`、`new`、`old` | `relevance` | 按相关度、趣味度、最新发布或最早发布排序 |
| `--license` | `any`、`cc`、`public-domain` | `any` | 全部公开许可、CC、公共领域类 |
| `--date` | `YYYY-MM` 或 `YYYY-MM-DD` | 空 | 按拍摄日期筛选 |

文字和标签至少写一项。没有文字时，可以单独使用 `--tags`。

### Flickr Commons

Flickr Commons 收录图书馆、博物馆等机构公开的照片。例如搜索天文学照片：

```text
/flickr commons astronomy
/flickr 典藏 moon --sort interesting
```

参数与 `search` 相同，来源只限于 Flickr Commons。

### 用户公开照片

```text
/flickr user NASA on The Commons
/flickr user 12345678@N00
/flickr user https://www.flickr.com/photos/example/
```

可以写用户名、NSID 或个人页 URL，插件会通过 Flickr API 把用户名换成 NSID。个人页可以是标准的 `photos` 或 `people` 地址。

### 公开相册

直接粘贴相册地址最简单：

```text
/flickr album https://www.flickr.com/photos/example/albums/72100000000000000
/flickr album example 72100000000000000
```

Flickr 需要同时知道相册主人和相册 ID。完整 URL 里已经包含这两项，插件会自动读取。不用 URL 时，就像第二条命令那样依次写出来。

### 继续浏览

```text
/flickr more
/flickr more 5
/flickr 更多 3
```

不写数量时继续看 1 张，一次最多 5 张。当前这一页看完后，插件会继续向 Flickr 读取下一页，直到没有更多照片。

私聊按用户保存浏览位置，群聊按“群号 + 用户”保存。因此你在一个群里翻页，不会影响群里其他人，也不会影响你在其他群的结果。15 分钟没有继续浏览后，记录会失效。

### 照片详情

```text
/flickr info
/flickr info 123456789
/flickr info https://www.flickr.com/photos/example/123456789/
/flickr info https://flic.kr/p/AbCdEf
```

后面不写内容时，显示你在当前会话最近看到的照片。也可以给出照片 ID、标准照片页或 `flic.kr` 短链接，直接查看指定照片。

---

## 🔐 网络、内容与许可边界

### 读取照片信息

- API 请求只发送到 `https://api.flickr.com/services/rest`，使用 HTTPS，限时 15 秒。
- 每次响应最多 2 MiB，并限制 JSON 深度和节点数。MIME（响应声明的数据类型）只接受 JSON 与 JavaScript 类型，内容必须是合法 JSON。响应不合格时，小青回复 `❌ Flickr 暂时不可用，请稍后再试`。
- API Key 只放进固定 API 的请求参数，不会出现在错误提示、日志和 QQ 回复中。
- 插件没有登录 Flickr 账号，只能读取公开照片。搜索和用户照片使用 `safe_search=1`，其他查询按 Flickr 对公开访问的规则返回内容。
- 标题、作者、标签和描述都会限制字符数，含有不可显示的控制字符时不使用原文。标题、作者和描述在显示前还会限制 UTF-8 字节数。

### 下载图片

- 图片只从 `https://live.staticflickr.com` 下载。每次下载和重定向都会检查域名、HTTPS 证书和 MIME。
- 图片限时 15 秒，最多 12 MiB、4000 万像素，每边最多 12,000 像素。只接受单帧的 JPEG、PNG、WebP 和 GIF。
- 图片下载失败或超出限制时，小青仍会发送照片说明，并提示 `⚠️ 图片下载暂时失败，可打开原图页查看`。

回复中的许可来自 Flickr 照片信息。展示 All Rights Reserved 照片不代表授权，复制、转载和再利用前，需要取得对应权利。

---

## 💾 数据与生命周期

| 数据 | 位置 | 上限与保留时间 |
| --- | --- | --- |
| 图片缓存 | `data/flickr/images/` | 最多 256 项、256 MiB，保留 1 小时 |
| 浏览记录 | 当前插件版本的内存 | 最多 512 个，每个保留 15 分钟 |
| API Key | `config/secrets.json` | Git 忽略这份文件，只存放在部署机器 |

重载插件或重启小青后，浏览记录会清空，图片缓存仍会保留。缓存按图片来源地址的哈希值命名，可随 `data/flickr/` 一起备份，也可以清理。

---

## 🩺 排障

| 提示 | 检查项 |
| --- | --- |
| `⚙️ Flickr API Key 未配置。…` | 检查 `plugins.flickr.api_key` 的层级和 JSON 格式。Key 应为 8～256 个字母、数字、点、下划线或连字符 |
| `⚙️ Flickr API Key 无效或已失效，请更新配置` | 在 App Garden 确认 Key 状态，再更新私密配置 |
| `❌ Flickr 暂时不可用，请稍后再试` | 检查公网、DNS、代理、Flickr 服务状态与调用频率，并核对用户 URL 是否正确 |
| `🔍 没有找到可发送的 Flickr 公共照片` | 放宽关键词、标签、日期或许可条件 |
| `🔍 Flickr 未找到对应的公开内容` | 核对用户、相册或照片是否存在且公开 |
| `⚠️ 图片下载暂时失败，可打开原图页查看` | 打开回复中的原图页，并检查静态图片域名和代理 DNS |
| `⏳ 当前没有可继续的 Flickr 结果，请先搜索或浏览精选` | 重新执行精选、搜索、用户或相册命令 |

---

## ✅ 开发验证

```bash
python -m pytest tests/plugins/flickr -q
python -m pytest tests/core/test_plugin_manifest_stability.py -q
python -m ruff check plugins/flickr tests/plugins/flickr
python -m ruff format --check plugins/flickr tests/plugins/flickr
```

单元测试覆盖 API 地址和响应、默认全部许可、筛选条件、用户与相册解析、短链接、会话隔离、翻页、图片检查、缓存、错误输入和密钥隐藏。配置有效 Key 后，还可以在 QQ 中测试真实 API。
