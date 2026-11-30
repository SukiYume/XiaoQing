# 💻 Shell

`shell` 让 Bot 管理员在 QQ 私聊或群聊里，让 Bot 所在的机器执行一条命令，并把输出发回来。比如查看磁盘占用、`git status` 或 Python 版本，不用另外登录这台机器。每条命令都在新进程里运行，从 Bot 进程的工作目录和环境变量开始。前一条命令切换的目录、设置的变量不会带到下一条。

---

## 🔐 权限与主机边界

> [!WARNING]
> 命令以运行 Bot 的系统账户执行。这个账户能读写的文件、能访问的网络和能管理的进程，命令也都能碰到。在群里执行时，输出全群可见，不要在群里查看密钥或私人文件。

只有 Bot 管理员能用这个命令，私聊和群聊都支持。启用列表只检查你要运行哪个程序，用来减少误操作。程序启动后能做什么，不受列表限制：只要启用了 `python`、`cmd`、`powershell` 这类解释器，就能用它们读写文件、访问网络和启动其他程序。内置的默认列表就包含这些解释器，以及 `shutdown`、`diskpart`、`reg` 等能改动系统的程序。

需要真正隔离主机时，请使用低权限系统账户、容器或专用执行服务。建议给 Bot 单独建一个低权限账户，并用 `whitelist_mode=replace` 只启用你确实需要的几个程序，配置见“命令启用与超时”。

谁能在主机上执行什么，由四处设置共同决定：消息接入时的鉴权、Bot 管理员列表、终端配置和启用列表。改动其中一处时，请四处一起检查。

---

## ⌨️ 命令

```text
/shell <命令>
/shell list
/shell help
```

`/shell` 也可以写成 `/sh` 或 `/exec`。第一次使用时，先发送 `/shell help` 查看当前终端、超时和示例，再发送 `/shell list` 查看能用哪些程序：

| 子命令 | 别名 | 你会看到 |
| --- | --- | --- |
| `list` | `列表`、`-l`、`--list` | 已启用的程序，分成“可执行”和“未找到”两组。缺少某个程序时，其余程序照常显示 |
| `help` | `帮助`、`?`、`-h`、`--help` | 当前终端、启用列表状态、超时、输出上限和路径写法 |

只发送 `/shell` 也会显示帮助。下面是 Git Bash 终端的示例：

```text
/shell pwd
/shell ls -la
/shell git status --short
/shell python --version
```

命令结束后，回复第一行是 `✅ 返回码: 0`，失败时是 `❌ 返回码:` 和具体数字。后面分开显示 `📤 stdout` 和 `⚠️ stderr`，没有输出时显示 `(无输出)`。

`cd`、`dir`、`copy`、`del` 等命令由命令解释器自己提供，没有对应的程序文件，直接执行会被拒绝，换成 Git Bash 终端也一样。需要时请写明解释器，例如在 Windows 的 `direct` 终端中发送 `/shell cmd /c dir`。

> [!WARNING]
> 启用 `cmd`、`powershell` 或 `python` 这类通用解释器，等于同时允许执行它能完成的所有操作。

---

## ⚙️ 终端配置

终端决定命令由谁来运行。设置写在 `config/config.json` 的 `plugins.shell.terminal`，省略时使用 `direct`。

### Git Bash

想在 Windows 上使用 `ls`、`grep` 等命令时，可以选择 Git Bash：

```json
{
  "plugins": {
    "shell": {
      "terminal": {
        "backend": "git-bash",
        "executable": "C:/Program Files/Git/bin/bash.exe"
      }
    }
  }
}
```

`executable` 必须填写。插件用 `--noprofile --norc -c` 启动 Git Bash，因此不会读取你的 profile 和 `.bashrc`，其中的别名和环境变量不会生效。

### Direct

`direct` 直接启动程序，中间没有命令解释器：

```json
{
  "plugins": {
    "shell": {
      "terminal": {
        "backend": "direct"
      }
    }
  }
}
```

插件把命令的第一个词当作程序。你可以写程序名，由 Bot 进程的 PATH 查找，也可以写明确的程序路径。随后插件通过 `create_subprocess_exec` 启动它。

---

## ⌨️ 命令启用与超时

这些设置写在 `config/secrets.json`：

```json
{
  "plugins": {
    "shell": {
      "whitelist": ["ls", "pwd", "git", "python"],
      "whitelist_mode": "replace",
      "timeout": 30,
      "disable_whitelist": false
    }
  }
}
```

| 字段 | 规则 |
| --- | --- |
| `whitelist` | 允许启动的程序名列表。没有配置时使用项目内置的默认列表 |
| `whitelist_mode=replace` | 默认值。只启用你写的程序 |
| `whitelist_mode=extend` | 在内置默认列表上加入你写的程序 |
| `timeout` | 大于 0 的有限秒数，默认 30。其他取值按 30 处理 |
| `disable_whitelist` | 只有 JSON 布尔值 `true` 会关闭启用列表，此后可以启动任意程序。解释器内建命令，以及下一节列出的复合语法和高风险写法仍会被拒绝 |

检查时只比较程序的文件名，不比较目录，也不区分大小写，Windows 还会去掉末尾的 `.exe`。因此用完整路径启动某个程序时，只要文件名在列表里就会通过。

空的 `replace` 列表会关闭所有程序。`whitelist` 的类型写错（例如写成字符串）时，会当作空列表，列表中不是字符串的项会被忽略，解释器内建命令也不会被启用。改完后发送 `/shell list`，确认实际启用了哪些程序。

---

## 🔐 执行边界

一条命令会先检查整行文字，再检查第一个词，全部通过后才交给终端执行。

**启动前会拒绝的写法**，关闭启用列表后也一样：

- 命令链接、管道、命令替换和变量展开，也就是含有 `;`、`&`、`|`、反引号或 `$` 的命令。这些字符写在引号里也会被拒绝，例如 `python -c "import os; print(1)"`。
- 多行输入。
- 追加重定向 `>>`，以及重定向到以 `/` 开头的路径。
- 预定义的高风险写法：`rm -rf`、`mkfs`、`dd if=`、`chmod 777` 和 fork bomb。

这项检查只比对文字，用来防止手误。同样的操作换一种写法就可能通过，不能把它当作安全隔离。

**执行时的限制**：

- 命令不能等待你的输入。它的标准输入接到空设备，所以只适合运行一次就结束、不需要交互的命令。
- 超过 `timeout` 时，返回码显示为 `-1`，并提示命令执行超时。
- stdout 和 stderr 合计最多读取 64 KiB 原始输出。超过后命令会被终止，返回码显示为 `-2`，并提示输出超过安全上限。
- 回复里的 stdout 和 stderr 正文合计最多 4000 字符。更长时保留开头和结尾，中间显示“已省略中间内容”。

**进程怎样收尾**：每条命令都在独立的进程组里运行。超时、任务取消或输出超限时，插件会终止这条命令和它启动的所有子进程。

在 Windows 上，插件会先把启动进程加入 Job Object（Windows 用来统一管理一组进程的机制），再让它启动你的命令。即使命令先退出，它留下的子进程也会一起被清理。因此不能用 `/shell` 启动需要一直运行的后台程序。

---

## 🔄 路径规则

在 QQ 里写路径时，建议统一使用 `/`，含空格的路径要加引号：

- Windows：`C:/workspace/a.txt`。
- Linux 和 macOS：`/home/user/a.txt`、`~/a.txt`、`./file`。

使用 `direct` 时，插件会把参数里的路径转换成当前系统的写法：

- `key=value` 中的路径也会转换。
- URL 保持原文。
- Windows 选项 `/c`、`/Y` 仍作为选项传递。
- `-c`、`-e`、`/c` 等选项后面的代码原样传给解释器。

使用 Git Bash 时，命令原样交给 Git Bash，由它解释路径和引号。

---

## 💾 审计

每次执行，日志会记录请求 ID、状态、返回码和命令长度，另外附上一个指纹。同一进程内，相同的命令会得到相同的指纹，方便你对上前后两条日志。Bot 重启后指纹会变化。

日志不记录原始命令、stdout、stderr 和配置中的密钥。

---

## 🩺 排障

| 现象 | 怎么处理 |
| --- | --- |
| 提示“Shell 终端配置不可用” | 核对 `backend` 和 Git Bash 的 `executable` |
| 提示“未在管理员命令启用列表中” | 核对 `whitelist` 与 `whitelist_mode`，再用 `/shell list` 确认 |
| 找不到程序，或 stderr 中出现 `FileNotFoundError` | 检查所选终端能否从 PATH 找到它，或写明确的程序路径 |
| 提示“依赖 shell 内建语义” | 写明对应的解释器，例如 `/shell cmd /c dir` |
| 提示“包含受限的危险模式” | 去掉“执行边界”中列出的字符或写法，每次只执行一条命令 |
| 返回码 `-1`，提示执行超时 | 调大 `timeout`。长时间任务请改用后台服务管理 |
| 返回码 `-2`，或中间内容被省略 | 让命令少输出一些，或先把结果写入你管理的文件，再查询摘要 |

---

## ✅ 开发验证

在仓库根目录运行：

```bash
python -m ruff check plugins/shell tests/plugins/shell/test_shell_plugin.py
python -m mypy plugins/shell
python -m pytest -q tests/plugins/shell/test_shell_plugin.py \
  tests/plugins/contracts/test_shell_jupyter_log_privacy.py -n 2
```
