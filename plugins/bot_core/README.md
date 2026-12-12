# Bot Core

刚装好小青，或者一时想不起命令怎么写，就从 Bot Core 开始。它告诉你本机能用哪些功能、每条命令怎么写，也是 Bot 管理员管理小青的入口。

在聊天窗口中发送：

```text
/help
```

你会看到按插件排列的功能导航。每个插件都有入口命令和一句说明，消息底部是翻页和搜索命令。只想看本机实际加载了哪些插件，就发送 `/plugins`。

Bot 管理员还可以查看配置和插件变更的生效方式，查看或修改密钥，让小青在某个群暂停普通回复，以及查看运行指标。

---

## 使用条件

- “Bot 管理员”指 `config/secrets.json` 中 `admin_user_ids` 列出的管理员身份（例如 `qq:123` 或 `tg:456`）。谁能在哪里使用某条命令，见下方命令表。
- `/set_secret` 与 `/get_secret` 读写 `secrets.json` 的内容，只供 Bot 管理员在私聊中使用。
- 这两个命令通过 Core 的 `secret_admin` 能力访问密钥。Core 按 `/set_secret` 在 Manifest（插件清单 `plugin.json`）中的权限声明签发这项能力，只交给能用该命令的人，每次读写前还会再检查一次。

---

## 命令

| 命令 | 场景与权限 | 功能 | 别名 |
|---|---|---|---|
| `/help [查询] [page N]` | 公开 | 分层浏览或搜索命令目录 | `/h` `/帮助` `/commands` `/命令目录` `/catalog` |
| `/help json [查询] [page N]` | 公开 | 导出结构化命令目录 | 同上 |
| `/reload` | Bot 管理员 | 显示重启服务的提示 | `/重载` |
| `/plugins` | 公开 | 已加载插件列表 | `/插件` |
| `/link`、`/link status`、`/link <code> [--merge]` | 公开，限私聊 | 签发认领码、查询绑定或认领主身份 | `/link code` 也可签发认领码 |
| `/unlink` | 公开，限私聊 | 解除当前账号的自助绑定，已合并数据保留在主账号 | 无 |
| `/闭嘴 [时长]` | Bot 管理员群聊 | 暂停当前群普通回复 | `/shutup` `/mute` `/安静` |
| `/说话` | Bot 管理员群聊 | 恢复当前群普通回复 | `/speak` `/unmute` |
| `/set_secret <路径> <值>` | Bot 管理员私聊 | 更新已有 secret 路径 | `/setsecret` `/设置密钥` |
| `/get_secret <路径>` | Bot 管理员私聊 | 查看脱敏值或对象键名 | `/getsecret` `/查看密钥` |
| `/metrics` | Bot 管理员 | 运行时间、调用量、成功率和慢插件 | `/stats` `/性能` `/指标` |

绑定后，副账号获得主账号的全部权限，包括管理员操作。认领码有效期为 10 分钟，请仅在自己的设备上使用。操作步骤和数据合并规则见[绑定同一人的账号](../../docs/06-configuration.md#绑定同一人的账号)。

完整子命令、权限、场景与错误样例可通过 `/help bot_core` 查看。

---

## 分层帮助

命令多时，不用在手机上翻一条很长的消息。你可以从插件开始，一层层找到需要的命令。每一步的回复都会给出下一步命令，照着复制就行：

```text
/help                         # 所有插件
/help pendo                   # 插件有哪些命令
/help pendo todo              # 某个命令有哪些子命令
/help pendo todo add          # 一条子命令的完整说明
/help pendo.pendo.todo.add    # 用命令码直接打开同一条说明
/help search 提醒             # 按关键词搜索
/help json pendo              # 导出 JSON 目录
```

命令码是每条命令的固定编号，会显示在完整说明末尾。没有子命令的条目会列出用法、别名、权限、场景、正确样例和错误样例。很长的用法会在两个参数之间换行，方便在手机上看。

总览每页显示 6 个插件。插件页、子命令列表和搜索结果每页显示 8 条，JSON 目录每页显示 12 条。内容不止一页时，在查询后面加 `page N` 翻页，例如 `/help page 2` 或 `/help pendo page 2`。查询词最多 128 个字符。

---

## 应用配置和插件修改

`/reload` 提示管理员重启小青。修改磁盘上的 `config.json`、`secrets.json` 或插件源码后，核对文件并重新启动服务。启动时 Core 读取配置、校验插件清单并加载插件。

管理员可在私聊中使用 `/set_secret` 更新已有的密钥字段。保存成功后，后续调用读取新发布的配置快照。

---

## 群静音

群里暂时不需要小青参与普通聊天时，Bot 管理员可以发送 `/闭嘴`。后面不写时长就是 10 分钟，只写数字按分钟算，也可以用分钟、小时或中文单位：

```text
/闭嘴
/闭嘴 30
/闭嘴 30m
/闭嘴 30min
/闭嘴 1.5h
/闭嘴 2小时
/闭嘴 30分钟
```

例如发送 `/闭嘴 30m`，小青会回复 `🤐 好的，我会安静 30 分钟`。时长必须大于 0，最长 24 小时。想提前恢复时，发送 `/说话`。

静音只影响当前群。期间不会触发普通聊天和 URL 自动解析，命令和进行中的会话（Session）照常响应，只喊机器人名字也会有应答。静音状态只保存在内存中，重启服务后会清除。

---

## Secret 管理

这两个命令适合在服务运行时更新已有的 API Key、token 和插件凭据。

> [!WARNING]
> 命令里的新值会留在聊天记录中，`set_secret` 还会永久覆盖旧值。请只在受控的管理员私聊中执行。怀疑聊天记录已暴露凭据时，请轮换凭据。

### 路径

路径告诉小青要读取或修改 `secrets.json` 里的哪一项。每一段由字母、数字、下划线或连字符组成，段与段之间用 `.` 分隔：

```text
plugins.signin.yingshijufeng.sid
plugins.demo.api-key
admin_user_ids
```

`set_secret` 只更新已有路径。路径不存在时，小青会回复 `❌ 配置路径不存在`，不会自动新增。

写入时，Core 的 `SecretAdminService` 会再次检查权限，再由 `ConfigManager` 保存文件。保存成功后，Core 会发布新的配置版本（revision）。

要新增路径，请在磁盘上保存完整有效的 `secrets.json`，核对后重启服务。

### 值

能按标准 JSON 读取的值会保留原来的类型，例如布尔值、数字、列表和对象。其他输入都按字符串保存：

```text
/set_secret plugins.demo.enabled true
/set_secret plugins.demo.retries 3
/set_secret plugins.demo.tags ["a", "b"]
/set_secret plugins.demo.options {"mode": "safe"}
/set_secret plugins.demo.token plain-text-token
```

### 脱敏展示

更新成功后，或用 `/get_secret` 查看时，小青不会显示完整的值：

| 值类型 | 展示方式 |
|---|---|
| 少于 12 个字符的字符串 | `****` |
| 其他字符串 | 前后各 2 字符，中间 `****` |
| 数字与布尔值 | `****` |
| 列表 | `[<N values>]`，N 为元素数量 |
| 对象 | `{<N keys>}`，N 为键数量 |
| 其他类型 | `[hidden]` |

如果 `/get_secret` 的路径指向对象，小青会列出最多 20 个直属键名，超出部分显示“还有 N 个”。

日志只记录对应到配置项的路径。路径没找到时，连路径也不记，以免贴错位置的密钥进入日志。原始值和脱敏后的值都不记。

---

## 运行指标

想看小青是否经常出错或变慢，发送 `/metrics`。回复包含：

- 运行时间
- 总调用数
- 成功率
- 平均耗时
- 慢调用数
- 错误数
- 最多 5 个最慢插件

某项没有数据或数据无效时，会显示 `n/a`。插件名称里的换行和多余空白会合并成空格，最多显示 64 个字符。指标服务没启用时，小青回复 `❌ Metrics 未启用`，没有数据时回复 `❌ 无法获取 Metrics 数据`。

---

## 数据与生命周期

插件负责解析命令、调用功能和整理回复。配置、指标和静音状态由 Core 对应的服务保存或管理。

---

## 排障

1. 找不到命令时，发送 `/help bot_core` 查看当前命令目录。
2. 功能没有响应时，发送 `/plugins` 确认插件已经加载。
3. 响应慢或经常出错时，发送 `/metrics` 查看插件错误与延迟。
4. 权限检查或密钥更新失败时，用日志中的 request ID 找到同一次操作，并检查 secret revision（密钥配置版本）。

---

## 开发验证

```bash
python -m pytest -q tests/plugins/bot_core/
python -m ruff check plugins/bot_core tests/plugins/bot_core/test_bot_core.py
python -m mypy plugins/bot_core
```
