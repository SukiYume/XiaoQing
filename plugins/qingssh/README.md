# QingSSH

Bot 管理员可以在私聊或群聊里登录另一台服务器。连上后，直接发文字就能执行远端命令，切换的目录会保留到下一条命令，输出和服务器上的图片会发回聊天。你可以在聊天里添加服务器，也可以从 Bot 主机的 `~/.ssh/config` 导入。命令运行太久时，可以随时终止。

---

## 权限与依赖

> [!WARNING]
> 远端命令使用目标 SSH 账号的权限。能用这个插件的人，就能以这个账号读取、修改或删除服务器上的内容。请只把 Bot 管理员权限交给可信的人，并给 Bot 单独准备低权限的 SSH 账号。在群里连接时，命令和输出全群可见。

所有命令都只有 Bot 管理员能用，私聊和群聊都支持。服务器配置、私钥、保存的密码和 Bot 管理员列表，共同决定谁能登录哪台服务器。改动其中一项时，请一起检查。

在仓库根目录安装 SSH 依赖：

```bash
python -m pip install -e ".[ssh]"
```

安装后重启小青以加载插件。没有安装 `paramiko` 时，插件仍会加载，但连接服务器时会提示安装。

---

## 命令

第一次使用时，按下面四步操作：

1. 从可信渠道核对目标服务器的指纹，并写入 Bot 主机上 Bot 账户的 `~/.ssh/known_hosts`。没有这条记录，插件会拒绝连接。
2. 在私聊里发送 `/ssh add`，按提示填写名称、主机、端口、用户名和认证方式。看到 `✅ 服务器添加成功！` 就表示已保存。中途超过 5 分钟没有输入，添加过程会结束。发送 `取消` 可以直接退出。
3. 发送 `/ssh <服务器名>`。看到“SSH 会话已开始”，就表示已经连上。
4. 发送 `pwd`，稍后会收到当前目录和“命令执行完毕”。用完后发送 `退出`，断开连接。

全部入口和别名如下：

| 功能 | 推荐入口 | 等价写法 |
| --- | --- | --- |
| SSH 管理与连接 | `/ssh` | `/SSH` `/远程` `/ssh连接` `/sshconnect` |
| 断开连接 | `/ssh断开` | `/sshdisconnect` `/ssh退出` |
| 服务器列表 | `/ssh列表` | `/sshlist` `/ssh服务器` |
| 添加服务器 | `/ssh添加` | `/sshadd` |
| 删除服务器 | `/ssh删除` | `/sshremove` `/sshdel` |
| 导入 SSH config | `/ssh导入` | `/sshimport` |
| 查看 SSH config | `/sshconfig` | `/ssh配置` |
| 活跃连接状态 | `/ssh状态` | `/sshstatus` `/ssh连接数` `/sshactive` |

表里的独立入口和 `/ssh` 的同名子命令作用相同，权限、参数和连接方式也相同。例如 `/ssh列表` 等于 `/ssh list`。`/ssh` 的子命令如下：

```text
/ssh help
/ssh list
/ssh add [名称 主机 [端口] [用户名]]
/ssh remove <服务器名>
/ssh import [Host名|all|全部]
/ssh config
/ssh status
/ssh disconnect [服务器名]
/ssh <服务器名>
/ssh <用户名>@<服务器名>
```

子命令也可以写成中文别名：`帮助`、`列表`、`添加`、`删除`、`导入`、`配置`、`状态`、`断开`，`/ssh help` 另接受 `?`，`/ssh remove` 另接受 `del`。

只发送 `/ssh`，可以看到已保存的服务器、SSH config 中的 Host 和简短用法。`/ssh <用户名>@<服务器名>` 只在这次连接中更换用户名，不会改动保存的配置。

`/ssh add` 有两种用法：

- **逐步添加**：不带参数，可以选择密码、私钥或 SSH Agent。SSH Agent 是在 Bot 主机上替你保管私钥的程序。密码只能在管理员私聊中设置。
- **快速添加**：写上名称和主机，也可以继续写端口和用户名。端口默认 22，用户名默认 `root`。要填写用户名，必须同时填写端口。快速添加使用 SSH Agent 认证，连接时也会查找 Bot 主机上的默认私钥。

> [!WARNING]
> `/ssh remove <服务器名>` 会立即删除这台服务器的配置和保存的密码，并断开所有用户到它的连接，没有二次确认。私钥文件不会被删除。
>
> `/ssh status` 会列出所有用户的连接，包括用户标识和群号。请在私聊中使用，避免把这些信息发到群里。

---

## 服务器配置

添加或导入的服务器（profile）保存在：

```text
data/qingssh/servers.json
```

使用私钥登录的配置示例：

```json
{
  "myserver": {
    "host": "192.168.1.100",
    "port": 22,
    "username": "root",
    "auth_type": "key",
    "key_path": "/home/bot/.ssh/id_rsa"
  }
}
```

`key_path` 是 Bot 主机上的路径，运行 Bot 的账户必须能读取这个文件。从 SSH config 导入的条目另有 `proxycommand` 或 `proxyjump`，没有 `IdentityFile` 时 `auth_type` 是 `agent`。`auth_type` 决定认证方式：

| `auth_type` | 认证方式 |
| --- | --- |
| `agent` | 使用 SSH Agent，也会查找 Bot 主机上的默认私钥 |
| `key` | 使用 `key_path` 指定的私钥 |
| `password` | 使用管理员在私聊中设置的密码 |

管理员在私聊中用 `/ssh add` 输入的密码，由 Core 密钥存储保存。`servers.json` 只保存指向密码的引用 `password_ref`，不含密码本身。在群里添加服务器时，只能选择密钥或 SSH Agent，选择密码会被拒绝。

`servers.json` 读取失败时，插件拒绝后续的添加、导入和删除，避免用空内容覆盖原文件。修好文件后重启 Bot。

在聊天里填写的内容会按下面的规则检查：

- 服务器名称：最多 50 个字母、数字、下划线或连字符。
- 主机：有效的 IP 或主机名，最长 253 个字符。
- 端口：1～65535。
- 用户名：最多 64 个字母、数字、点、下划线或连字符。
- 私钥路径：文件必须已经存在。

---

## SSH config 导入

如果 Bot 主机已经有 `~/.ssh/config`，就不用再逐项填写。先发送 `/ssh config`，查看其中写明名称的 Host。名称中带 `*` 或 `?` 的条目不会显示。

这些 Host 可以直接用 `/ssh <Host>` 连接。想保存到 `servers.json`，就发送 `/ssh import <Host>`。`/ssh import all` 会导入所有可用且尚未保存的 Host，只发送 `/ssh import` 则列出可以导入的 Host。

需要经过跳板机时，支持下面两种写法：

- 只经过一台跳板机的 `ProxyJump`。
- 插件能识别出跳板机的 `ssh -W` ProxyCommand。

插件不会在本机执行 ProxyCommand，只会从 `ssh -W` 中读取跳板机信息，再自己建立连接。多级跳板和其他本地命令都会被拒绝。

> [!WARNING]
> 每次连接都会用 `~/.ssh/known_hosts` 核对 Host Key，目标服务器和跳板机都一样。新主机没有记录，或者指纹发生变化时，连接会被拒绝。请管理员先从可信渠道核对指纹，再更新 `known_hosts`。

---

## 会话操作

连接成功后，发起连接的管理员会在当前私聊或群里进入 Core Session，也就是 Core 保存的多轮会话。此后直接发送的文字会作为远端命令执行。群里其他人的消息不受影响。

```text
pwd
cd /srv/app
git status
help
停止
退出
```

执行远端命令时，Bot 会先回复 `🚀 命令已启动` 和命令原文，再发送输出和结束状态。一条命令最多 10000 个字符。前一条命令还在运行时，不会执行新命令。

| 会话输入 | 行为 |
| --- | --- |
| 普通文本 | 在当前远端目录执行 POSIX Shell 命令 |
| `cd <路径>` | 单独发送时，后续命令都会使用新的目录 |
| `help`、`帮助` | 显示会话内命令 |
| `状态`、`status` | 当前服务器、目录、环境变量数和已执行命令数 |
| `历史`、`history` | 最近 20 条命令。识别出含密码、token 等凭据的命令不会保存 |
| `!!` | 重复上一条保存的命令 |
| `停止`、`stop`、`cancel`、`ctrl+c` | 终止正在运行的远端命令 |
| `showimg <路径> [--page N]` | 查看远端图片，见“远程图片” |
| `退出`、`取消`、`exit`、`quit`、`q` | 终止正在运行的命令，关闭会话与 SSH 连接 |

`cd` 与其他命令写在一行时，例如 `cd /srv/app && git status`，切换的目录只对这一行有效。单独发送 `export NAME=value`，可以给后续命令设置环境变量。值必须完整写出，不能让 Shell 展开变量或命令。一个会话最多 64 个变量，单个值最多 4096 个字符，全部名字和值合计最多 32768 个字符。

不同用户、不同聊天和不同服务器使用各自的连接，目录和环境变量互不影响。会话空闲 10 分钟后结束，再次连接时从新的会话开始。

> [!WARNING]
> 命令运行时，也要在 10 分钟内给会话发一次消息。例如发送 `状态`，Bot 会提醒命令仍在运行，空闲时间也会重新计算。否则会话到期后，连接会在下一次检查时断开，但远端进程可能还在运行。很长的任务请用服务器自己的后台任务工具管理。

### 停止命令

发送 `停止` 后，插件先向远端命令发送 `TERM`，请它退出。约 2 秒后还没有确认退出时，再发送 `KILL` 强制结束。最后，插件会关闭本地通道。

- 插件收到远端的进程编号（PID），并确认命令已经结束时，会显示“远端命令已确认停止”。
- 还没收到 PID，或者无法确认命令是否结束时，会显示“远端进程状态未知”。请登录服务器检查。

目标服务器必须有 POSIX `sh` 和 `kill`。能停止哪些进程，还取决于有没有 `setsid`：

- 有 `setsid` 时（Linux），命令在独立的进程组里运行，`停止` 会结束整组进程。
- 没有 `setsid` 时（macOS、Windows 上的 OpenSSH + Git Bash），命令作为普通后台进程运行，`停止` 只能结束这个进程。它启动的子进程可能需要你手动清理。

---

## 输出预算

按时间或消息长度合并远端输出。每条命令为结束摘要保留一个发送名额。开头字符预算或普通消息名额用尽时，摘要会显示还能容纳的末尾内容。输出被截断时，原始输出保存在 Bot 主机的以下位置。

```text
data/qingssh/command_outputs/ssh-output-*.txt
```

保存后，聊天窗口会显示归档文件名。输出没有被截断时不留归档。归档达到自己的上限时，也只保留开头和结尾。

任务被取消时，插件会尝试终止远端进程，并清理临时归档。如果因命令超时或你发送 `停止` 而终止命令，但无法确认远端状态，Bot 会在聊天中明确提示。

> [!WARNING]
> 归档保存原始输出，其中可能有密码或私人数据。请限制谁能读取这个目录。归档数量超过 `archive_retention_files` 时，最旧的文件会被自动删除，需要长期保存的输出请另行备份。

你可以在 `config/config.json` 的 `plugins.qingssh` 下调整连接和输出上限。下面是全部字段和默认值，都可以省略：

```json
{
  "plugins": {
    "qingssh": {
      "command_timeout_seconds": 30,
      "max_connections": 32,
      "delivery_max_actions": 6,
      "delivery_max_text_chars": 10000,
      "delivery_max_message_chars": 1800,
      "delivery_head_chars": 6000,
      "delivery_tail_chars": 2000,
      "delivery_send_interval_seconds": 0.35,
      "delivery_send_timeout_seconds": 5,
      "archive_max_bytes": 67108864,
      "archive_tail_bytes": 1048576,
      "archive_retention_files": 20
    }
  }
}
```

| 字段 | 取值范围 | 说明 |
| --- | --- | --- |
| `command_timeout_seconds` | 0 或正数 | 交互会话中每条命令的超时秒数 |
| `max_connections` | 至少 1 | 最多同时保持多少条 SSH 连接 |
| `delivery_max_actions` | 2～20 | 每条命令的输出最多发多少条消息 |
| `delivery_max_text_chars` | 1024～60000 | 每条命令的输出最多发送多少字符 |
| `delivery_max_message_chars` | 256～3000 | 每条消息最多多少字符 |
| `delivery_head_chars` | 至少 256 | 输出过长时，保留的开头字符数 |
| `delivery_tail_chars` | 至少 128 | 输出过长时，结尾最多保留多少字符。还受单条消息长度限制 |
| `delivery_send_interval_seconds` | 0～60 | 相邻两条消息至少间隔多少秒 |
| `delivery_send_timeout_seconds` | 大于 0，至多 300 | 每条消息最多等待多久发送完成 |
| `archive_max_bytes` | 1 MiB～1 GiB | 单个归档文件的字节上限，超过后只保存开头和结尾 |
| `archive_tail_bytes` | 64 KiB～`archive_max_bytes` 的一半 | 归档过大时，为结尾保留的字节数 |
| `archive_retention_files` | 1～1000 | 最多保留多少个归档文件 |

除了单个取值，输出设置之间还要满足两个条件：

- `delivery_head_chars`、`delivery_tail_chars` 与给结束消息预留的 512 字符，合计不能超过 `delivery_max_text_chars`。
- `delivery_head_chars` 不能超过 `delivery_max_message_chars × (delivery_max_actions - 1)`。

超时、输出或归档设置不符合要求时，会话中的命令不会执行，Bot 会提示 `❌ QingSSH 输出配置无效` 和具体原因。`max_connections` 的处理不同：不能转换成整数时使用 32，小于 1 时使用 1。达到连接上限后，新连接会被拒绝。

在交互会话中，`command_timeout_seconds` 设为 0，表示不限制单条命令的时间。你需要用 `停止` 结束长时间命令，也要按“会话操作”中的说明避免会话到期。agent 的命令不使用这项设置，时限由 agent 请求带的 `timeout_seconds` 决定，最长 86400 秒，agent 怎样取值见[小青 agent](../xiaoqing_agent/README.md)。

---

## 远程图片

在会话中发送 `showimg`，就能把服务器上的图片发到聊天窗口：

```text
showimg plot.png
showimg *.png
showimg plot-??.jpg
showimg ./*
showimg ./plots/*.png
showimg ./* --page 2
showimg /srv/charts/*.jpg --page 3
```

路径可以用 `./`、相对目录或绝对目录。目录名要写完整，只有最后的文件名可以用 `*`、`?` 和 `[]` 匹配多个文件。例如，`./plots/*.png` 会查找当前目录下 `plots` 子目录里的所有 PNG。匹配文件名时区分大小写。

图片按文件名的字典序排列，每页 5 张。第一页不用写 `--page`，后面的页在命令末尾加 `--page N`。回复会给出上一页和下一页的命令，你可以翻看所有匹配的图片。

插件按扩展名识别 `.png`、`.jpg`、`.jpeg`、`.gif`、`.bmp`、`.webp` 和 `.svg`，匹配到的其他文件不会发送。每条图片消息会依次显示它在全部结果中的序号、图片总数、远端文件名和图片，单张最大 10 MiB。某张图片下载失败或投递被拒绝时，Bot 会报告错误，并继续处理其他图片。

图片先通过 SFTP 下载到 Bot 主机 `data/qingssh/images/` 下的临时文件，交给通道后就会删除。发送异常或任务取消时也会清理。目录里残留的文件，下一次 `showimg` 会按保留 1 小时、最多 64 个、合计最多 64 MiB 先清理一遍。

---

## 生命周期

定时任务 `cleanup` 每分钟运行一次（`silent` 方式，不发消息），断开那些聊天会话已经结束的连接，不影响小青 agent 正在使用的一次性连接。关闭 Bot 时，插件会终止正在运行的命令，关闭 SSH、跳板和 SFTP 连接，并清理临时归档。

---

## 小青 agent 命令

有权使用 `/ssh` 的人，也可以让小青的 agent 查看服务器或执行远端命令。`/ssh` 要求 Bot 管理员权限，agent 同样遵守这项要求。

`xiaoqing_agent` 通过 `qingssh.agent_command` 服务完成这两项操作。Core 会根据发起人能否使用 plugin.json 中声明的 `/ssh`，决定是否把这个服务交给 agent。

- 查看服务器时，只返回名称、主机、端口、用户名和是否经过跳板机，不包含认证材料。
- 执行命令时，每次新建一条连接，用完立即断开，不会占用你的 `/ssh` 会话。返回的输出最多 2,000,000 字符。
- 命令超时或任务被停止时，插件会按“停止命令”中的步骤终止远端进程。
- 启动命令的方式与交互会话相同：有 `setsid` 时使用独立进程组，没有时使用普通后台进程。

---

## 日志与审计

日志只记录操作类型、状态、长度、计数和错误类别。日志不会记录远端命令、输出、密码、私钥内容、主机凭据和你发送的文字。

---

## 排障

| 现象 | 怎么处理 |
| --- | --- |
| 提示缺少 Paramiko | 运行 `python -m pip install -e ".[ssh]"`，随后重启小青 |
| 提示 Host Key 不匹配，或新主机无法连接 | 从可信渠道核对服务器指纹，再更新 Bot 账户的 `~/.ssh/known_hosts` |
| 认证失败 | 核对 `auth_type`、私钥和 SSH Agent。使用密码时，确认 Core secret 中仍有对应的密码 |
| 跳板连接失败 | 检查 `ProxyJump`、`ssh -W` 参数和跳板机的 Host Key |
| 提示连接达到上限 | 用 `/ssh status` 查看连接，断开不需要的连接，或调大 `max_connections` |
| 提示 QingSSH 输出配置无效 | 按“输出预算”检查提示中的字段和两个组合条件 |
| 命令超时 | 调整 `command_timeout_seconds`，或在会话中发送 `停止`。如果提示远端状态未知，请登录服务器检查 |
| 聊天窗口只显示部分输出和归档文件名 | 到 Bot 主机的 `data/qingssh/command_outputs/` 查看对应文件 |
| 会话已经结束 | 重新发送 `/ssh <服务器名>`。如果结束前还有命令在运行，请先登录服务器检查 |
