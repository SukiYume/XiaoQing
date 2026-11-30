# 📓 Jupyter

Bot 管理员可以在 QQ 私聊或群聊里运行 Python。前一条命令定义的变量，后一条还能继续用，画出的图也会直接发回聊天。

代码运行在内核里。内核就是一个持续运行的 Python 进程，变量保存在它的内存中。每个用户在每个私聊或群里都有自己的内核，互相看不到变量。代码较长时，可以用 REPL 模式分几条消息输入，再一次运行。

---

## 🔐 权限与运行边界

> [!WARNING]
> 代码以运行 Bot 的系统账户执行，能使用这个账户的文件、网络、CPU 和内存。请只把 Bot 管理员权限交给可信的人，并用低权限账户或容器等操作系统手段限制资源。群里的代码和输出全群可见。

两个命令都只有 Bot 管理员能用，私聊和群聊都支持。

使用前，在仓库根目录安装可选依赖：

```bash
python -m pip install -e ".[jupyter]"
```

安装后发送 `/reload` 重载插件。只缺少 Jupyter 依赖时，插件仍会加载，帮助命令也能用，但执行代码、启动 REPL 或管理内核时会提示 `❌ Jupyter 依赖不可用`。

插件还用 Pillow 检查图片，`jupyter` 这组依赖里不包含它，缺少时插件无法加载。还没有安装时，请运行 `python -m pip install -e ".[plugins]"`。

---

## ⌨️ 命令

先发送 `/py print("hello")`。第一次运行会自动启动内核，然后返回 `hello` 和耗时。再试试变量：先发送 `/py x = 2`，再发送 `/py x + 1`，会得到 `>>> 3`。

<!-- manifest-command-aliases:start -->
| 功能 | 推荐入口 | Manifest 等价别名 |
| --- | --- | --- |
| 执行 Python 或启动 REPL | `/jupyter` | `/py` `/python` |
| 管理当前用户内核 | `/kernel` | `/内核` |
<!-- manifest-command-aliases:end -->

```text
/py print("hello")
/py -t 60 print("bounded")
/py --timeout=30 print("bounded")
/py repl
/py help
/kernel status
/kernel start
/kernel restart
/kernel shutdown
/kernel help
```

代码可能要跑很久时，把时限写在代码最前面，例如 `/py -t 60 <代码>`。支持 `-t <秒>`、`--timeout <秒>` 和 `--timeout=<秒>`，默认值和范围见“内核与输出预算”。时限后面的文字会原样作为 Python 代码执行。

内核命令各有用途：

- `/kernel status` 显示内核是否运行、已执行次数和运行时间。只发送 `/kernel` 也一样。
- `/kernel start` 提前启动内核。平时不用手动启动，执行代码时会自动启动。
- `/kernel restart` 重启内核，**所有变量都会清空**。
- `/kernel shutdown` 关闭内核，变量同样会清空。

子命令也可以写成下面的别名：

- `/py repl`：`interactive`、`交互`。
- `/py help` 和 `/kernel help`：`帮助`、`?`；`/kernel help` 另接受 `-h`。
- `/kernel status`、`start`、`restart`、`shutdown`：`状态`、`启动`、`重启`、`关闭`；`shutdown` 另接受 `stop`、`停止`。

---

## 💬 REPL 会话

函数、循环等较长的代码，可以分几条消息输入。发送 `/py repl` 后，你发的每段文字都会加到缓冲区，Bot 会回复当前总行数。代码暂时不会执行，直到你发送 `run`：

| 输入 | 作用 |
| --- | --- |
| `run`、`执行`、`运行` | 执行缓冲区里的全部代码，成功后清空 |
| `show`、`显示`、`buffer`、`缓冲区` | 预览缓冲区。内容较长时预览会截断，执行时仍使用全部代码 |
| `clear`、`清空`、`reset` | 清空缓冲区 |
| `help`、`帮助`、`?` | 显示 REPL 帮助 |
| `退出`、`取消`、`exit`、`quit`、`q` | 结束 REPL 会话 |

`run` 固定使用默认时限。需要更长时间时，请直接用 `/py -t <秒>` 执行。缓冲区和代码的上限见“内核与输出预算”。

如果代码报错，缓冲区会原样保留。你可以继续补充代码再发送 `run`，也可以发送 `clear` 后重新输入。某行代码恰好与前四行的控制词相同时，在开头加一个空格，Bot 就会把它当作代码。

如果你正在使用另一个插件的会话，`/py repl` 会提示你先发送 `退出`。

---

## 📌 内核与输出预算

| 项目 | 上限或时间 |
| --- | ---: |
| 单次代码 | 16000 字符、32 KiB |
| REPL 缓冲区 | 64 行，每行 3000 字符 |
| 执行时限 | 默认 30 秒，范围 0.1～600 秒 |
| 文本输出 | 最多收集 64 KiB，最多显示 2000 字符 |
| 图片数量 | 最多 5 张 |
| 单张图片 | 5 MiB、2000 万像素 |
| 图片合计 | 10 MiB |
| 内核实例 | 全局最多 64 个 |
| 内核空闲期 | 约 5 分钟 |
| REPL 空闲期 | 10 分钟 |

达到不同上限时，会有不同结果：

- **代码或缓冲区过长**：Bot 会告诉你上限，这次输入不会执行，也不会加入缓冲区。
- **显示内容过长**：回复末尾会出现“输出已截断”，代码仍会正常执行完。
- **代码超时，或者文本、图片合计超过收集上限**：插件会中断代码，并在回复中说明原因。插件会先等内核恢复空闲，恢复后原有变量还在。如果约 2 秒内没有恢复，就会重启内核，变量会清空。重启也失败时，会关闭或隔离这个内核。
- **图片不符合要求**：插件只发送通过检查的静态 PNG。超过单张上限、格式不对或多于 5 张的图片会被跳过，其余结果照常发送。

> [!NOTE]
> 超时后，内核可能已经重启。继续使用之前的变量前，先用 `/kernel status` 查看已执行次数和运行时间。如果数字从头开始，就需要重新运行前面的代码。

---

## 🔐 审计与隐私

日志只记录操作类型、状态、代码长度和一个指纹，指纹无法还原成代码。日志不会记录代码正文、REPL 缓冲区、你的输入和异常正文。

---

## ⏰ 生命周期

内核在需要时启动，空闲约 5 分钟后自动关闭，其中的变量也会丢失。卸载插件、重载插件或关闭 Bot 时，所有内核都会关闭。

REPL 会话单独计时，空闲 10 分钟后结束。因此你可能仍在 REPL 中，但内核已经关闭：缓冲区里的代码还在，之前运行得到的变量没有了。下次执行时会启动新的内核。

---

## 🩺 排障

| 现象 | 怎么处理 |
| --- | --- |
| 提示 Jupyter 依赖不可用 | 运行 `python -m pip install -e ".[jupyter]"`，随后 `/reload` |
| 插件无法加载，日志提示缺少 `PIL` | 运行 `python -m pip install -e ".[plugins]"`，再重启 Bot |
| 内核启动失败 | 检查 Python 环境、`ipykernel`、进程权限和启动日志 |
| 执行超时 | 用 `-t` 加长时限，检查代码里的循环和外部 I/O |
| 提示输出超过安全上限 | 少打印一些内容，或减少图片数量、缩小图片尺寸 |
| 内核状态异常 | 发送 `/kernel restart` 换一个干净的内核，原有变量会清空 |
| 提示“内核关闭状态无法确认，实例已隔离” | 插件无法确认旧进程已经退出，不会再使用这个内核。检查 Bot 主机上是否残留内核进程，再重新执行代码 |
| 启动 REPL 时提示已有其他会话 | 发送 `退出` 结束当前的 Core Session（Core 保存的多轮对话状态），再发送 `/py repl` |

---

## ✅ 开发验证

在仓库根目录运行：

```bash
python -m pytest -q tests/plugins/jupyter/test_jupyter.py \
  tests/plugins/jupyter/test_jupyter_contracts.py \
  tests/plugins/jupyter/test_jupyter_lifecycle.py \
  tests/plugins/jupyter/test_jupyter_manager_contracts.py \
  tests/plugins/contracts/test_shell_jupyter_log_privacy.py
python -m ruff check plugins/jupyter
python -m mypy plugins/jupyter
```
