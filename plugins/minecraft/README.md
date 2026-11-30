# ⛏️ Minecraft

这个插件把 QQ 私聊或群聊连接到一台正在运行的 Minecraft Java Edition 服务器。连接后，大家可以查看在线玩家、从 QQ 向游戏里说话，Bot 管理员还能执行服务器命令。如果 Bot 能读取服务器的日志文件，游戏里的聊天、上下线、死亡和进度也能转发到 QQ。

插件不负责启动或停止 Minecraft 服务器，需要你自己管理。

---

## 🔐 权限与命令

第一次使用时，先按“配置”一节设置服务器，然后由 Bot 管理员在目标私聊或群里发送：

```text
/mc connect default
/mc list
/mc say 大家好
```

连接成功时，会显示 `✅ 已连接到 <host>:<port>` 和日志监控状态。`/mc list` 返回在线玩家。`/mc say` 没有收到服务器的其他文字时显示 `✅ 已发到游戏`，游戏里能看到这条消息。

三个命令在私聊和群聊里都能用。每个私聊或群使用自己的连接，连接、断开和 `/mc run` 只给 Bot 管理员使用，其余用法所有人可用：

<!-- manifest-command-aliases:start -->
| 功能 | 推荐入口 | Manifest 等价别名 |
| --- | --- | --- |
| Minecraft 管理 | `/mc` | `/minecraft` |
| 直接连接 | `/mcconnect` | `/mc连接` |
| 直接断开 | `/mcdisconnect` | `/mc断开` |
<!-- manifest-command-aliases:end -->

| 用法 | 说明 |
| --- | --- |
| `/mc help` | 显示帮助，不需要连接（所有人） |
| `/mc connect <配置名>` | 按配置名（profile）读取设置并连接服务器（Bot 管理员） |
| `/mc status` | 查看本会话连接的服务器地址、端口和日志监控状态（所有人） |
| `/mc list` | 查看在线玩家（所有人） |
| `/mc say <消息>` | 用自己的 QQ 名字对全部在线玩家说（所有人） |
| `/mc tell <玩家名> <消息>` | 悄悄对一名玩家说（所有人） |
| `/mc run <服务器命令>` | 原样执行一条 RCON 命令（Bot 管理员） |
| `/mc disconnect` | 关闭本会话的连接（Bot 管理员） |
| `/mcconnect <配置名>` | 等价于 `/mc connect <配置名>` |
| `/mcdisconnect` | 等价于 `/mc disconnect` |

`/mc connect` 另有别名 `连接`，`/mc disconnect` 为 `断开`，`/mc status` 为 `状态`，`/mc run` 为 `执行`，`/mc help` 为 `帮助`、`?`。

> [!WARNING]
> `/mc run` 会把内容原样交给服务器执行，能更改游戏、踢人或关闭服务器。执行前请核对命令，以及 `/mc status` 中的服务器地址。群里任何人都能用 `/mc status` 看到服务器地址和端口，不希望公开时，请改在私聊中连接。

`/mc say` 和 `/mc tell` 用 `tellraw` 发送纯文字。`/mc say` 在游戏里显示为 `[QQ] <QQ 名字> 消息`，`/mc tell` 显示为 `[QQ] <QQ 名字> 悄悄对你说: 消息`。消息会合并成一行，最多 256 个字符和 1024 字节。`@a`、`@e` 等目标选择器，以及消息里写的命令，都只会显示成文字，不会执行。`/mc tell` 的玩家名只能是 1～16 个字母、数字或下划线。

---

## ⚙️ 配置

插件通过 RCON 连接服务器，这是 Minecraft 服务端自带的远程命令接口。按下面三步设置。

第一步，在服务端的 `server.properties` 中启用 RCON，然后重启服务端：

```properties
enable-rcon=true
rcon.port=25575
rcon.password=replace-with-a-strong-password
```

第二步，在 `config/config.json` 的 `plugins.minecraft.servers` 下写服务器地址。每台服务器起一个配置名，下面的例子有 `default` 和 `staging` 两台：

```json
{
  "plugins": {
    "minecraft": {
      "servers": {
        "default": {
          "host": "127.0.0.1",
          "port": 25575,
          "log_file": "C:/minecraft/logs/latest.log"
        },
        "staging": {
          "host": "mc.internal.example",
          "port": 25575,
          "log_file": ""
        }
      }
    }
  }
}
```

第三步，在 `config/secrets.json` 中用相同的配置名保存 RCON 密码。端口和密码都要与服务端一致：

```json
{
  "plugins": {
    "minecraft": {
      "default": "replace-with-a-strong-password",
      "staging": "replace-with-another-strong-password"
    }
  }
}
```

各字段的规则如下：

| 字段 | 规则 |
| --- | --- |
| 配置名（profile） | 1～64 个字母、数字、下划线、点或连字符 |
| `host` | 主机名或 IP，不能含空格或控制字符，最长 253 个字符 |
| `port` | 1～65535 的整数，默认 25575 |
| RCON 密码 | 只能写在 `config/secrets.json` 的同名项中，UTF-8 上限 4096 字节 |
| `log_file` | 空字符串表示不转发日志；相对路径以 `plugins/minecraft/` 为基准 |

`log_file` 必须是 Bot 主机能读取的文件。连接时如果打不开这个文件，Bot 会提示“配置路径不可用，已仅连接 RCON”，服务器命令仍能正常使用。

---

## 🔐 RCON 安全

> [!WARNING]
> Source RCON 用明文传输密码和命令，能监听这段网络的人都能看到。不要把 RCON 端口直接开放到公网。

请按下面的方式保护连接：

- 让服务端的 RCON 只监听回环地址。
- Bot 在另一台主机上时，通过 SSH 本地端口转发或受保护的隧道连接。
- 防火墙只放行 Bot 主机。
- 给 RCON 单独设置一个强密码。

协议格式参阅 [Valve Source RCON Protocol](https://developer.valvesoftware.com/wiki/Source_RCON_Protocol)。

---

## 🔐 连接与响应边界

- 每个私聊或群各用一条连接。再次连接成功后，旧连接会关闭。
- 一条命令最多 4096 UTF-8 字节。
- 服务器一次最多返回 1 MiB。超过后，插件会关闭连接并提示响应超过安全上限。
- 发到 QQ 的文字最多 4000 字符和 12 KiB，超出时末尾会显示“响应已截断”。插件会移除 ANSI、C0 与 C1 控制字符。
- 较长的响应会分成几段传回。如果插件没有及时收到后续内容，会先显示已经收到的部分，并提醒“响应可能不完整”，然后关闭底层网络连接。
- 响应只收到一半、服务器断开，或者响应不符合 RCON 协议时，命令会显示失败，底层网络连接也会关闭。
- 上面这些情况下，私聊或群仍保留原来的服务器设置。你下次执行命令时，插件会自动重新连接并认证。只有重连也失败时，才需要检查服务器或重新执行 `/mc connect`。

> [!WARNING]
> `/mc run` 超时或连接中断时，服务器可能已经执行了命令。先检查游戏里的实际结果，再决定是否重试。

日志里的命令、响应、连接目标和日志路径只记录长度与指纹，不记录内容。指纹只用来在当前进程中核对内容是否相同，Bot 重启后会变化。

---

## 💾 日志转发

设置 `log_file` 后，Manifest（插件的 `plugin.json`）中的 `check_log` 任务每 5 秒检查一次日志，只转发 `INFO` 日志里能识别的这些事件：

- 玩家聊天。
- 玩家加入与离开。
- 玩家死亡。
- 玩家进度。

消息会发到建立连接的私聊或群。**私聊连接后就能收到转发，群还必须是 `check_log` 定时任务的目标群**。在 `config/config.json` 中设置目标群：

```json
{
  "plugins": {
    "minecraft": {
      "schedules": {
        "check_log": {
          "group_ids": [123456789]
        }
      }
    }
  }
}
```

没写 `group_ids` 时，使用全局的 `default_group_ids`。写成空列表时，不向任何群转发。

如果当前群不在目标群里，连接时会提示游戏消息不会转发到这里，但服务器命令可以正常使用。连接后再把群从目标列表移除，插件会暂停检查这个群对应的日志。把群加入目标列表后，如果它连接时还不是目标群，需要重新执行 `/mc connect`。

第一次启用时，插件从日志末尾开始，不会转发旧内容。之后它会记住读到哪里，也就是“游标”，保存在：

```text
data/minecraft/log_cursors/
```

是否更新游标，取决于 QQ 的发送结果：

| 发送结果 | 插件怎样处理 |
| --- | --- |
| 成功 | 更新游标，继续读取后面的日志 |
| 结果未知，例如等待回执超过 3 秒 | 也会更新游标。这批消息可能没有送达，但不会重复刷屏 |
| 明确失败或发送异常 | 保留游标，下一轮再试 |

日志换成新文件、被截短，或者最后一行还没有写完时，插件也能正确继续读取。

---

## 📌 转发预算

日志很多时，插件会限制每次读取和发送的数量：

| 项目 | 当前上限 |
| --- | ---: |
| 单次文件读取 | 最新 1 MiB |
| 单次保留的匹配事件 | 最新 1000 个 |
| 每个连接每轮展示的事件 | 12 个 |
| 所有连接每轮发送的 QQ 消息 | 5 条 |
| 单条 QQ 消息 | 1800 字符、6000 UTF-8 字节 |
| 每个连接的事件额度（token bucket） | 最多 24，每秒恢复 0.5 |

每展示一个事件，会用掉 1 个额度。例如，额度用完后等待 10 秒，会恢复 5 个。

一轮放不下的事件，以及因日志太多而跳过的内容，不会逐条补发，消息里会写明数量。连接超过 5 个时，插件会在每轮换一个起点，让各个连接轮流发送。

---

## ⏰ 生命周期

卸载插件、重载插件或关闭 Bot 时，所有 RCON 连接都会关闭，内存中的发送额度也会清除。之后需要 Bot 管理员重新执行 `/mc connect`。游标保存在数据目录中，重新连接后会从上次的位置继续。

---

## 🩺 排障

| 现象 | 怎么处理 |
| --- | --- |
| 提示 RCON 认证失败 | 核对服务端密码、连接时使用的配置名和 `config/secrets.json` 中的密码 |
| 提示 RCON 连接不可用或操作超时 | 检查监听地址、端口、防火墙和隧道 |
| `/mc say` 执行失败 | 先用 `/mc list` 检查连接，再核对服务端是否允许执行 `tellraw` |
| QQ 收不到游戏消息 | 先看 `/mc status`，再核对 `log_file`、Bot 账户的读取权限和 `check_log` 目标群 |
| 提示响应已截断 | 换一条输出更少的服务器命令，或在服务端控制台查看完整输出 |
| 提示响应可能不完整 | 在服务端控制台查看完整输出，下一条命令会自动重新连接 |

---

## ✅ 开发验证

在仓库根目录运行：

```bash
python -m pytest -q tests/plugins/minecraft/test_minecraft.py \
  tests/plugins/minecraft/test_minecraft_flood.py \
  tests/plugins/minecraft/test_minecraft_rcon_results.py
python -m ruff check plugins/minecraft
python -m mypy plugins/minecraft
```
