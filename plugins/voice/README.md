# 🎙️ Azure Voice

想让小青把一句话说出来，可以用 Azure Speech 把文字变成语音。先按下文填好 Azure 密钥，再发送：

```text
/语音 你好，我是小青
```

小青会发送一条说“你好，我是小青”的 QQ 语音。命令对所有用户开放。获授权的插件也可以使用相同的语音功能。

> [!WARNING]
> 插件没有限制每个人每天的使用次数。需要重新合成时会使用部署者的 Azure 资源，可能产生费用。相同文本、区域和音色设置命中缓存时，不会再次请求 Azure。

---

## ⌨️ 命令与服务

```text
/语音 <文本>
/念 <文本>
/tts <文本>
/语音 help
```

文字去除首尾空白后，长度为 1～500 个字符。成功时，命令会返回 OneBot（QQ 连接协议）的 `record` 消息段，也就是一条语音。发送 `/语音 help` 或 `/语音 帮助` 可查看用法。

`voice` 还提供一项服务，目前由 `smalltalk` 用来把部分文字回复变成语音：

| 服务 | 回调 | 当前调用方 |
| --- | --- | --- |
| `voice.synthesize_text` | `convert_text_to_voice` | `smalltalk` |

Core 会检查 Manifest（插件清单 `plugin.json`）中的调用者白名单，只把这项能力交给允许的插件。调用成功时，它会得到与命令相同的语音消息段。合成失败时返回 `None`。

---

## ⚙️ 凭据与音色

先在 Azure 门户中创建语音（Speech）资源，取得密钥和所在区域，再填写 `config/secrets.json`：

```json
{
  "plugins": {
    "voice": {
      "subscription_key": "AZURE_SPEECH_KEY",
      "region": "southeastasia",
      "voice_name": "zh-CN-XiaomoNeural",
      "style": "cheerful",
      "role": "Girl",
      "proxy": ""
    }
  }
}
```

`subscription_key` 和 `region` 要来自同一个 Azure Speech 资源，其他项按需要修改：

| 字段 | 规则 |
| --- | --- |
| `subscription_key` | 必填，Azure Speech 订阅密钥 |
| `region` | Azure 区域，默认 `southeastasia` |
| `voice_name` | 音色名，默认 `zh-CN-XiaomoNeural` |
| `style` | SSML（语音合成标记语言）中的说话风格，默认 `cheerful` |
| `role` | SSML 中的角色，默认 `Girl` |
| `proxy` | 可选的 HTTP 或 HTTPS 代理 URL，空字符串表示直接连接 |

`region`、`voice_name`、`style`、`role` 太长或含有非法字符时，插件会使用默认值，不会另外提示错误。订阅密钥与代理凭据不会出现在聊天、公开配置和日志里。

`subscription_key` 缺失或无效时，命令会回复 `语音合成失败`。

> [!WARNING]
> `proxy` 的类型或地址格式不对时，插件会忽略它并直接连接 Azure，不会提示代理无效。需要通过代理访问时，请先检查地址格式，并确认代理能正常工作。

---

## 🔄 合成流程

1. 插件根据文本、区域和全部音色设置查找缓存。这些内容都相同时，直接返回已有的 MP3。
2. 没有找到缓存时，插件请求 Azure Speech 合成 MP3。
3. 插件检查音频，写入缓存，再以 OneBot 语音消息段返回。

几个人同时请求同一段语音时，只要文本、区域和音色设置相同，后面的请求就会等第一个请求保存缓存。第一次合成成功后，大家使用同一份音频。如果合成失败，后面的请求会依次重试。

插件最多同时请求 2 次 Azure，后面的新请求会等待。

---

## 🔐 响应与缓存边界

| 项目 | 上限 |
| --- | ---: |
| 文本 | 500 个字符 |
| 每次 Azure 请求的总时间 | 60 秒 |
| 单个音频 | 10 MiB |
| 缓存 | 2048 项、256 MiB、7 天 |

每次 Azure 请求的 60 秒不包括排队时间。连接最多等 10 秒，读取数据时最多等 45 秒。

插件只接受音频类型或通用二进制数据类型的响应，并检查内容开头是不是 MP3。请求出错、响应太大或格式不对时，命令会回复 `语音合成失败`。

缓存文件位于：

```text
data/voice/audio/
```

文本、区域和全部音色设置共同决定缓存文件名。因此换了音色后，不会误用原来的音频。缓存文件损坏时，插件会删除它并重新合成。

---

## 🩺 排障

命令出错时通常只回复 `语音合成失败`。请查看运行日志中的事件，再按下表处理：

| 日志或现象 | 检查项 |
| --- | --- |
| `config.missing` | 核对 `plugins.voice.subscription_key` |
| `azure.http_error`，状态为 401 或 403 | 核对密钥、Azure 资源权限，以及密钥与 `region` 是否属于同一资源 |
| `azure.http_error`，状态为 400 | 核对 `voice_name`、`style` 和 `role` 是否受该音色支持 |
| `azure.request_failed` | 核对代理 URL、代理连通性与网络权限 |
| `azure.audio_invalid` | 检查 Azure 或代理是否返回了 MP3 以外的内容 |
| 语音服务调用被拒绝 | 核对 Manifest 的服务调用者白名单 |
| `audio.cache_budget_exceeded` 或缓存写入失败 | 检查 `data/voice/audio/` 权限、磁盘空间和缓存状态 |

---

## ✅ 开发验证

在仓库根目录运行：

```bash
python -m pytest -q tests/plugins/voice/test_voice.py \
  tests/core/test_app_plugin_capabilities.py
python -m ruff check plugins/voice tests/plugins/voice/test_voice.py
python -m mypy plugins/voice
```
