# 03 - 插件开发指南

中文 | [English](en/03-plugin-development.md)

这篇文档讲怎么写插件，也是 `plugin.json` 全部字段的唯一参考。跟着教程，你会先写出一个适用于各个通道的问候命令 `greet_demo`，再给同一个插件加上会话、定时任务和持久数据，最后学会调用别的插件。只想查函数签名时，直接看 [API 签名速查](05-api-reference.md)，账号、范围和回复目标的约定见[系统架构](02-architecture.md#账号范围与回复目标)。

> [!TIP]
> 开始前先按[快速开始](01-getting-started.md)把 Bot 跑起来。只写一个简单命令时，读完[创建命令插件](#创建命令插件)就够了，后面的章节用到时再看。

每个插件独立管理代码、配置和数据目录，能够在其他插件缺席时单独加载。跨插件协作通过 Core 签发的能力完成。提供方在清单的 `services` 中声明接口，调用方用 `uses_services` 申请，并处理服务缺席、超时和执行失败。插件从 `core.sdk` 导入接口，从 `core.shared` 导入通用工具，从 `core.sdk.address` 和 `core.sdk.types` 读取地址与标准消息。应用装配、内部调度和协议实现分别由 `core.app`、`core.runtime` 和各通道子包负责。

---

## 插件信任模型

插件是受信任的 Python 代码。它和 Bot 在同一个进程里运行，操作系统权限也一样：Bot 能读的文件，插件都能读。所以安装插件之前，部署者要确认来源并审查代码。

Core 给每个插件准备自己的配置、secret 和数据目录，按声明签发 capability（插件能调用的 Core 功能），限制每次调用的时间和并发，并负责加载和关闭插件。

> [!WARNING]
> 这些机制用来管理正常的插件，挡不住恶意代码。部署时只装可信插件，给 Bot 最小的系统权限，网络服务只监听回环地址，需要对外访问时走受控的反向代理。

Core 为每个插件限制同时运行和等待的调用数。排队和执行共用一次调用的截止时刻，默认限时 60 秒。队列满时，命令返回繁忙提示；超时返回超时提示，关闭中的插件拒绝新调用。同步函数在线程退出后释放名额。限额和时限见[插件执行配置](06-configuration.md#插件执行配置)。

---

## 创建命令插件

在 `plugins/` 目录下新建 `greet_demo` 目录，放入空的 `__init__.py`，在 `plugin.json` 声明命令。

```json
{
  "name": "greet_demo",
  "commands": [{
    "name": "greet_demo",
    "triggers": ["greet_demo", "示例问候"],
    "help": "向指定名字问好",
    "usage": "/greet_demo <名字>",
    "examples": ["/greet_demo 小青"],
    "invalid_examples": ["/greet_demo"],
    "effect": "read"
  }]
}
```

在 `main.py` 实现命令。

```python
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, segments


async def handle(request: PluginRequest, context) -> Segments:
    if request.args:
        return segments(f"你好，{request.args}！")
    return segments("用法：/greet_demo <名字>")
```

启动或重启小青后发送 `/示例问候 小青`，会收到“你好，小青！”。`triggers` 里的每个词都能触发这条命令，路由把它解析为清单里的命令名 `greet_demo`。触发词后面要跟空白或消息结尾，`/示例问候小青` 匹配不到命令。

命令、会话、闲聊、定时任务、生命周期、服务和 `forget` 的入口函数都写成 `async def`。`owner_data` 回调和网页的 `app` 函数是普通函数。

---

## 代码与验证约定

业务实现放在本插件包内，包内使用相对导入。可选服务通过 `context.capabilities` 访问。测试核对入口返回值和 Bot 对外行为。仓库的验收检查见[上线前验证](01-getting-started.md#上线前验证)。

---

## 插件目录与发行资源

`greet_demo` 有三个文件就够了。命令多了，或者要带上模板时，常见的目录是这样（`example` 目录位于 `plugins/` 下）：

```text
example/
├── __init__.py
├── plugin.json
├── main.py
├── handlers/
│   ├── __init__.py
│   └── commands.py
├── resources/
│   └── template.json
└── README.md
```

把模板和静态文件放入插件的发行包，在 `pyproject.toml` 的 setuptools package data 中声明相应路径。运行数据写入 `context.data_dir`。部署代码、清单及资源后重启进程。

`entry` 写成从插件目录开始、用 `/` 分隔的 `.py` 文件路径，比如 `main.py` 或 `handlers/main.py`。路径里的每一段都是 ASCII 标识符（字母、数字和下划线，不以数字开头），Core 把它们当模块名导入，所以不能写绝对路径、反斜杠、`.` 或 `..`。入口不能是 `__init__.py`，多层路径的第一层也不能叫 `data`。写错时清单校验失败，插件不加载。

---

## Manifest 参考

你可以在 `greet_demo` 的 `plugin.json` 上慢慢加功能，用到哪个字段再查哪个。Core 不接受下面没列出的字段。清单有任何不合规的地方，整个插件都不加载，其余插件照常加载，启动日志里会有一条 ERROR 级的 `plugin.load.failed`。常见的原因有：字段名拼错或类型不对、`name` 和目录名不一致、命令触发词冲突、必需的依赖缺失、声明的回调函数在入口模块里找不到、`init` 不是 `async def`。

### 顶层字段

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `name` | string | 必填 | 插件名，和目录名一致，也是数据目录名。只能是小写 ASCII 的 Python 标识符 |
| `version` | string | `0.0.0` | 插件版本 |
| `description` | string / `null` | `null` | 给用户看的功能摘要 |
| `author` | string / `null` | `null` | 作者信息 |
| `entry` | string | `main.py` | Python 入口，从插件目录写起的路径，规则见上文 |
| `enabled` | boolean | `true` | 要不要加载这个插件 |
| `concurrency` | `parallel` / `sequential` | `parallel` | `parallel` 允许同一插件的几次调用同时运行，`sequential` 一次只运行一个 |
| `commands` | array | `[]` | 命令，可以一层层带子命令 |
| `schedule` | array | `[]` | 按 cron 运行的定时任务 |
| `dependencies` | array | `[]` | 插件要导入的 Python 模块 |
| `message_roles` | array | `[]` | 声明插件担任的路由角色，可选 `default_chat`、`ambient_chat` 和 `url` |
| `owner_data` | string / `null` | `null` | 个人数据预检与合并回调的函数名，见[个人数据归属](#个人数据归属) |
| `services` | array | `[]` | 提供给别人调用的服务，字段见[声明式服务与 capability](#声明式服务与-capability) |
| `web` | object / `null` | `null` | 插件的网页，字段见[网页字段](#网页字段) |
| `uses_services` | string[] | `[]` | 要调用的服务名 |
| `capabilities` | string[] | `[]` | 向 Core 申请的 capability，可申请的名字见 [Manifest capability 集合](#manifest-capability-集合) |
| `forget` | string / `null` | `null` | 忘掉一个范围时 Core 调用的入口函数名，见 [`forget(scope, context)`](#forgetscope-context) |

`owner_data` 和 `forget` 的值是入口模块里的函数名，不能以下划线开头。函数不存在时，插件加载失败。

插件要用第三方库时，把导入用的模块名写进 `dependencies`。比如处理图片的库，安装时叫 `Pillow`，导入时叫 `PIL`，所以写：

```json
{
  "name": "PIL",
  "required": true,
  "description": "图片处理"
}
```

每一项都有这三个字段：

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `name` | string | 必填 | Python 模块名，Core 用 `importlib.util.find_spec` 查找它 |
| `required` | boolean | `true` | 缺了它还加载不加载插件：`true` 不加载；`false` 照常加载并记一条 INFO 日志，适合缺了也能显示帮助、或者只少一部分功能的模块 |
| `description` | string / `null` | `null` | 这个依赖用来做什么 |

Core 会在导入插件前检查这些模块在不在，但不负责安装。依赖要通过 `requirements.txt`、项目 extra 或部署环境自己的包管理来装。

`dependencies` 只管 Python 模块。要用其他插件的功能，就写 `services` 和 `uses_services`。加载时，Core 核对服务的调用方和回调函数：`uses_services` 里的服务如果写了 `callers` 又没有列上你，你的插件加载失败。提供方的回调函数不存在，或同名服务已经由别的插件提供，提供方的插件加载失败。服务此刻能不能用，到调用时再查。

### 命令字段

`greet_demo` 的命令是一条顶层命令，能用这些字段：

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `name` | string | 必填 | 固定的命令名，也是命令 code 的一部分。同一个插件里不能重复（不分大小写），不含点和空白 |
| `triggers` | string[] | 必填 | 顶层触发词，至少一个，不能重复，区分大小写，每个都不含点和空白 |
| `list_in_agent` | boolean | `true` | Agent 是否把此顶层命令及其子命令列入工具目录。命令权限由 `permission` 决定。必须写 `true` 或 `false` |
| `help` | string | 必填 | 功能摘要，不能是空白 |
| `usage` | string | `/<首个 trigger>` | 完整用法，写了就不能是空白 |
| `permission` | `public` / `bot_admin` / `group_admin` | `public` | 谁能用 |
| `contexts` | `private` / `group` 数组 | 两者 | 能在哪里用，写了就至少要有一项 |
| `priority` | integer | `0` | 顶层命令的匹配优先级，数值大的先匹配 |
| `max_args_length` | 正整数 | 省略时不限 | 顶层命令参数的字符数上限，超出时 Core 回复“命令参数不能超过 N 个字符” |
| `examples` | string[] | `[]` | 正确样例，最多 16 条，每条不能是空白 |
| `invalid_examples` | string[] | `[]` | 参数、场景或权限不对的样例，最多 16 条，每条不能是空白 |
| `effect` | `read` / `write` / `send` / `delete` / `execute` | 不声明 | 命令做的是什么：只查询、改动数据、以小青的身份往外发、删掉找不回来的数据，还是运行参数里的代码，见[命令性质](#命令性质) |
| `secret_args` | 正整数 | 省略时参数不带凭据 | 参数里带密钥、Cookie、令牌这类凭据时，写凭据从第几个参数起，见[带凭据的参数](#带凭据的参数) |
| `subcommands` | array | `[]` | 子命令 |

一条命令有几种操作时，就把它们拆成子命令，子命令下面还能再分。子命令用这些字段：

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `name` | string | 必填 | 规范名，同一级里不能重复，匹配时不分大小写，不含点和空白 |
| `aliases` | string[] | `[]` | 别名，同一级里不能重复，也不能和规范名相同，匹配时不分大小写，每个都不含点和空白 |
| `shortcuts` | string[] | `[]` | 直达这个子命令的顶层快捷词，同一个节点里不能重复（不分大小写），每个都不含点和空白，见[快捷入口](#快捷入口) |
| `help` | string | 必填 | 功能摘要，不能是空白 |
| `usage` | string | 必填 | 完整用法，不能是空白 |
| `match` | `prefix` / `exact` | `prefix` | `prefix` 后面可以跟业务参数。`exact` 后面不能再有别的文字，有的话就停在父命令 |
| `permission` | 权限枚举 | 继承父节点 | 可以比父命令更严；写得比父命令宽松时，仍按父命令的权限 |
| `contexts` | 场景数组 | 继承父节点 | 可以比父命令更少，写了就至少要有一项 |
| `examples` | string[] | `[]` | 正确样例，最多 16 条，每条不能是空白 |
| `invalid_examples` | string[] | `[]` | 错误样例，最多 16 条，每条不能是空白 |
| `effect` | `read` / `write` / `send` / `delete` / `execute` | 叶子继承父节点；带子命令的节点不继承 | 见[命令性质](#命令性质) |
| `secret_args` | 正整数 | 省略时参数不带凭据 | 不继承父节点，见[带凭据的参数](#带凭据的参数) |
| `subcommands` | array | `[]` | 下一层子命令 |

比如 `example` 插件要做一个待办命令，能查看，也能添加：

```json
{
  "name": "todo",
  "triggers": ["todo", "待办"],
  "help": "管理待办",
  "usage": "/todo <subcommand>",
  "effect": "read",
  "examples": ["/todo list"],
  "invalid_examples": ["/todo mystery"],
  "subcommands": [
    {
      "name": "list",
      "help": "查看待办",
      "usage": "/todo list",
      "match": "exact",
      "effect": "read",
      "examples": ["/todo list"],
      "invalid_examples": ["/todo list extra"]
    },
    {
      "name": "add",
      "aliases": ["新增"],
      "help": "添加待办",
      "usage": "/todo add <内容>",
      "effect": "write",
      "examples": ["/todo add 写周报"],
      "invalid_examples": ["/todo add"]
    }
  ]
}
```

Core 给“添加待办”生成固定的命令 code `example.todo.add`，由插件名 `example`、命令名 `todo` 和子命令名 `add` 组成。处理命令时，匹配到哪条子命令、后面还剩什么参数，都能从 `context.command_invocation` 取到，写法见 [`handle()`](#handle)。

写多层命令时还要注意：

- 一个插件的全部命令最多 8 层、512 个节点。
- 父子命令的权限不一样时，按更严的算。`group_admin` 允许当前群的群主、群管理员和 Bot 管理员使用，`bot_admin` 只允许 Bot 管理员使用。
- 子命令能用的场景，要父子两边都允许。没有一个共同场景时，插件不会加载。

几条命令都能匹配时，Router 先比 `priority`，再比触发词长度。两个插件的触发词和 `priority` 都一样时，Core 在登记命令时报 `CommandConflictError`，后来的插件加载失败，已经占用这个触发词的插件照常工作。

#### 快捷入口

某个子命令用得多时，可以在这个子命令上写 `shortcuts`，给它几个顶层快捷词。`/<快捷词> <参数>` 等同于写出到这个子命令的完整路径，再接 `<参数>`。发行的插件里，Pendo 把 `待办` 声明成 `/pendo todo` 的快捷词，下面只列出相关字段：

```json
{
  "name": "todo",
  "aliases": ["task", "t", "待办", "任务"],
  "shortcuts": ["待办"],
  "usage": "/pendo todo <add|list|view|done|cancel|undone|edit|delete> [args...]",
  "effect": "read"
}
```

这样 `/待办 list today` 和 `/pendo todo list today` 是同一条命令：

- 处理器收到的是规范写法：`request.command` 是顶层命令名 `pendo`，`request.args` 是 `todo list today`，`context.command_invocation` 停在 `todo` 下面的 `list` 节点。处理器不用认识快捷词。
- 权限、场景、`effect` 和 `secret_args` 都取解析到的节点，子命令只声明一份。`/待办 list` 是查询，`/待办 delete` 是删除。
- 快捷词和顶层触发词一起匹配，同样区分大小写，优先级用所在顶层命令的 `priority`。它和任何一个触发词或别的快捷词相同、`priority` 也相同时，同样报 `CommandConflictError`。
- 命令目录里，快捷词记在这个节点的 `shortcuts` 上，不另算一条顶层命令，所以 `/help` 和 agent 的命令清单里，子命令的说明只有一份。`/help` 在这个节点上标出快捷入口，`/help 待办` 打开的就是 `/pendo todo` 的说明。

`shortcuts` 只能写在子命令上。顶层命令要多一个叫法时，在 `triggers` 里加一个词。

#### 命令性质

`effect` 说明命令做的是什么。agent 这类调用方只看这项声明，不需要为某个插件写专门的代码。它有五个值：

| 值 | 用在什么时候 |
|---|---|
| `read` | 只查询或计算，只在当前会话回话。为了回话去抓取外部内容、刷新自己的结果缓存，或者过一会儿在同一个会话里接着回话，也算 `read` |
| `write` | 新增或修改数据和状态，包括用户的记录、设置、外部设备或服务的状态，以及结果会改动这些数据的后台作业。标完成、标取消（记录还在）、编辑和开关都算 |
| `delete` | 删掉本人用普通命令找不回来的数据、记录或凭证，比如删一条记录、清空一个列表、退出登录或吊销保存的凭证、覆盖密钥、忘掉、重置 |
| `send` | 以小青的身份往当前会话以外发，比如别的会话、别的人或外部服务 |
| `execute` | 运行参数里给的代码或命令，做什么由参数决定，比如 Python、Shell、服务器命令，以及交给编程助手、智能设备或另一个 agent 去办的一段要求 |

声明时看处理器实际做了什么，不按命令名猜。`read` 和 `write` 按命令留下了什么来分：除了自己的结果缓存，没有改动任何人的数据、设置或外部状态，就是 `read`。比如 `/arxiv` 抓取并筛选当天的论文，把列表发回当前会话，写 `read`；`/arxiv feedback` 记下一条反馈，写 `write`。一条命令按参数不同，既能写也能删时，写 `delete`。比如 `set <值>` 和 `set clear` 是同一个节点，就写 `delete`。发行的插件每条命令都有声明。

没写 `effect` 时，有没有子命令，结果不同：

- **叶子命令**（没有子命令）继承父命令的声明。
- **命令组**（带子命令，包括顶层命令）只算自己写的，没写就是没有声明。

命令组的处理器常常自己按参数分发，所以不能继承。比如处理器认 `del`，Manifest 里却漏了这个子命令，`/todo del 1` 就会停在 `/todo`。如果这时按继承来的 `read` 执行，删除就会被当成查询。

所以命令组的 `effect` 只写它自己做的事。写 `read` 前先核对两点：

1. 不带参数，或带了认不出的参数时，它都不改任何数据。
2. 处理器里每个会改数据的分发词（包括别名），都有对应的子命令，并且标了 `write`、`delete`、`send` 或 `execute`。

其他情况这样选：

| 命令组自己的处理器 | 写什么 |
|---|---|
| 核对不了上面两点，或者有默认写入分支（比如把自由文本解析后保存） | `write` |
| 会删数据 | `delete` |
| 会运行参数里的代码 | `execute` |

命令组写了 `write`、`delete` 或 `execute` 时，子命令要各自写明，不然叶子命令会继承命令组的声明。

小青 agent 会按 `effect` 这样处理：

- 在同一个任务里，完全相同的 `write`、`delete`、`send`、`execute` 命令不会执行第二遍，读命令可以重复执行。有些命令文字完全相同，每次执行的结果却不同，比如逐步撤销，也要照实写 `write`。需要重复时，agent 会先问发起人。
- 定时任务到点时没有人在场。私聊里排的任务，agent 按下表处理：

| 命令 | 没有人在场时 |
|---|---|
| `read` | 直接执行 |
| `write` | 记成待批准项，等发起人在私聊里点头。他对这串定时任务说过不用再问的命令码除外 |
| `execute` | 记成待批准项，同样等他点头。只有一字不差的那条命令文本才能免问 |
| `delete`、`send` 和一路都没声明的命令 | 一律等他点头，不能免问 |

群里排的任务到点时只执行 `read`。其余命令不执行，也不记成待批准项，agent 在回复里请发起人本人到群里说。更多规则见 [xiaoqing_agent](../plugins/xiaoqing_agent/README.md#定时任务)。

#### 带凭据的参数

命令的参数里带密钥、Cookie、令牌这类凭据时，在清单里用 `secret_args` 写明凭据从第几个参数起。参数按空白分隔，从 1 数起，从这个参数到行尾都是凭据。它告诉替人执行这条命令的调用方：这一段不能留在记录里，它前面的参数照常记录。发行的插件里，`bot_core` 的 `/set_secret <路径> <值>` 从第二个参数起是凭据，下面只列出相关字段：

```json
{
  "name": "set_secret",
  "triggers": ["set_secret", "setsecret", "设置密钥"],
  "permission": "bot_admin",
  "contexts": ["private"],
  "usage": "/set_secret <路径> <值>",
  "effect": "delete",
  "secret_args": 2
}
```

`secret_args` 是不小于 1 的整数，写成 `true` 或 `0` 时插件加载失败。顶层命令和子命令都可以写，各算各的：子命令不继承父命令的声明。

小青 agent 这样处理带这项声明的命令：

- 发起人在场时照常执行。Bot 管理员在私聊里说一句“把签到的 token 改成……”，她就替他执行 `/set_secret`。
- 这一轮结束、写记录之前，凭据换成 `〔已隐去〕`，任务记录、执行记录、办事会话和她的回复里都不留原值。要换掉的是凭据那一段的原文；它外面包着一对引号时，引号里面的文字也算；这两种写法在 JSON 字符串里的转义形式也算。不到 6 个字符的不换：这么短的值一换，记录里的普通文字也会跟着被换掉。凭据前面的参数留在记录里，比如上面的配置路径。
- 这个会话里已经存下的同样的值也一起隐去：更早的任务记录和执行记录由 agent 自己改写，聊天记录经 `chat.redact`，统一记忆经 `memory.record` 的 `redact`。哪一处没隐掉，她在回复里告诉发起人。
- 没人在场时不执行，也不记成待批准项，因为待批准项要原样保存命令文本。

`〔已隐去〕` 是 `core.shared.text.REDACTED`，6 个字符的下限是 `MIN_REDACT_CHARS`，替换用的函数见 [API 参考的文本边界](05-api-reference.md#文本边界)。

### 调度字段

想让 `greet_demo` 每天早上 8 点主动问好，就在 `schedule` 数组里加一项：

```json
{
  "handler": "scheduled_daily",
  "id": "greet_demo.daily",
  "cron": {"hour": 8, "minute": 0},
  "delivery": "broadcast",
  "group_ids": ["qq:123456789"],
  "description": "每日问候",
  "enabled": true
}
```

时间按 Bot 配置的时区算，`cron` 里写 `timezone` 可以单独指定。到点后，Core 调用 `main.py` 里的 `scheduled_daily()`，写法见[调度函数](#调度函数)。`qq:123456789` 是占位群地址：`plugin.json` 随仓库发布，不要写真实群号。真实群号要写进部署配置，后面会讲。

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `handler` | string | 必填 | 入口模块里的异步函数名，只接收 `context` |
| `cron` | object | 必填 | APScheduler `CronTrigger` 的参数 |
| `id` | string / `null` | `null` | 任务 ID，插件内不能重复。没写时用 `handler` |
| `delivery` | `broadcast` / `targeted` / `reply` / `silent` | `broadcast` | Core 怎么发送结果 |
| `group_ids` | string[] / `null` | `null` | 发到哪些群，每项写成 `通道名:群号`，不能重复。没写时用 `default_group_ids`。只有 `broadcast` 和 `targeted` 可以写 |
| `description` | string / `null` | `null` | 任务说明 |
| `enabled` | boolean | `true` | 启用还是停用这个任务 |

加载清单时，Core 检查 `delivery` 和 `group_ids`：`group_ids` 的写法不对、有重复，或者 `silent` 和 `reply` 任务写了它，插件都加载失败。所有插件加载完、登记任务时，Core 再检查处理函数、cron 和任务 ID。这一步发现处理函数不存在、cron 写错或任务 ID 重复，应用启动失败，日志里有原因。部署配置里 `enable_plugin_schedules` 为 `false` 时，Core 不登记任何插件定时任务，见[运行时与数据](06-configuration.md#运行时与数据)。

同一个任务一次只运行一个实例，上一次没跑完时，到点的这一次被跳过。调度晚了 60 秒以内的，仍会执行。

所有定时处理函数都返回 `list[ScheduledDelivery]`。本次没有消息时返回 `[]`；返回其他类型时，Core 记一条错误日志，什么也不发。投递模式决定可用的目标。

| 模式 | 适合什么 | Core 怎么做 |
|---|---|---|
| `broadcast` | 每个群都发同样的内容 | 用 `await scheduled_broadcast(context, segments(...))` 为每个配置的目标群生成一条投递。发往目标群以外的投递和私聊投递都会被拒绝 |
| `targeted` | 每个群内容不同，或者要私聊发给某个人 | 接收处理函数返回的 `list[ScheduledDelivery]`。群目标必须在这个任务的目标群里；也可以发私聊，目标用通道和用户标识，消息发到这个人的主账号 |
| `reply` | 有人请求，过一阵才有结果 | 接收处理函数返回的 `list[ScheduledDelivery]`，发回插件记下的请求所在会话，群目标不受群列表限制，私聊目标要带 `reply_owner` |
| `silent` | 只做维护 | 处理完成后返回 `[]`。这类任务没有投递目标，返回的投递都不会发送 |

任务运行时，`context.send_action` 只能发往本次任务的目标：`broadcast` 能发目标群，`targeted` 能发目标群和私聊，`reply` 和 `silent` 不能主动发送。

`broadcast` 和 `targeted` 按这个顺序找目标群，哪一处先写了就用哪一处：

1. 部署配置里的 `config.plugins.<插件名>.schedules.<任务 ID>.group_ids`
2. 任务里的 `group_ids`
3. 各通道的 `default_group_ids`

任务 ID 就是任务的 `id`，没写 `id` 时是 `handler`。比如要在自己的部署里给 `greet_demo.daily` 指定群，就把这段合并进 `config.json`，再把占位群号换成真的：

```json
{
  "plugins": {
    "greet_demo": {
      "schedules": {
        "greet_demo.daily": {"group_ids": ["qq:123456789"]}
      }
    }
  }
}
```

部署配置中的空列表表示这个任务没有目标群。变更部署配置后重启应用。

### 网页字段

插件要提供网页界面时，在 `web` 里声明。监听端口、登录、CSRF 检查和安全响应头由 Core 负责，页面怎么写、登录的人怎么识别见[插件网页](07-advanced.md#插件网页)。

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `app` | string | 必填 | 入口模块里的函数名，不能以下划线开头。所有插件加载完后，Core 调用一次 `app(context)`，它是普通函数，返回 ASGI 应用 |
| `path` | string / `null` | `null` | 需要登录的页面在登录站点里的位置，`/` 或 `/` 加一段小写路径，比如 `/demo`。这一段以小写字母开头，只含小写字母、数字和连字符，不能是 `session` 或 `shared`，也不能和别的插件重复 |
| `title` | string | 空 | 其他登录页面的导航里显示的名字。写了 `path` 就必须非空，写 `public` 时必须留空 |
| `hint` | string | 空 | 导航里名字下面的一句说明 |
| `public` | boolean | `false` | 公开页面，不用登录，在部署者配置的 `plugins.<插件名>.web_port` 端口上单独监听；没有配置端口时不启动，日志记 `web.port_missing` |

`path` 和 `"public": true` 必须二选一。`app` 指向的函数不存在时，插件加载失败。`app` 抛出异常、位置已被别的插件占用或端口被占用时，只有这个页面起不来，插件和 Bot 照常运行，日志里有原因。`web.enabled` 为 `false` 时，所有插件网页都不启动，见[网页服务](06-configuration.md#网页服务)。

---

## 运行入口

Core 在清单的 `entry` 模块中按名称查找入口。声明命令的插件须提供 `handle(request, context)`。缺少该属性时，整个插件加载失败，Core 以 ERROR 级别记录 `plugin.load.failed`。

### `handle()`

所有消息钩子接收相同的两个参数。`request.command` 是清单中的命令名，`request.args` 是命令参数，`request.text` 是去掉命令前缀和 Bot 名字之后的消息文本。`request.user_id`、`request.group_id` 和 `request.message_id` 由通道提供，有值时是整数或字符串。`request.event` 保留已规范化的消息段和扩展字段。`context` 提供本插件的配置、服务和会话。Core 在调用命令前检查权限、控制字符和清单声明的 `max_args_length`，没通过时直接回复原因，不调用你的函数。子命令从 `context.command_invocation` 读取。

```python
# 从 context 取出 Core 已校验权限的命令节点与剩余参数
invocation = context.command_invocation
node_name  = invocation.node.name
arguments  = invocation.arguments
```

拿前面的待办命令来说，用户发送 `/todo add 写周报` 时，`node_name` 是 `add`，`arguments` 是 `写周报`。

只按第一级子命令分发时，用这个函数更省事：

```python
# example/main.py (位于 plugins/ 下)
from core.sdk.router import resolve_context_subcommand

# 按 Core 解析结果分发一级子命令，避免绕过权限检查
action, arguments = resolve_context_subcommand(context, "example.todo", request.args)
if action == "add":
    return segments(f"记下了：{arguments}")
return segments("用法：/todo <subcommand>")
```

第二个参数写 `<插件名>.<命令名>`。函数返回 Core 解析到的子命令规范名，以及后面的参数。用户写的是别名 `新增` 时，也会得到 `add`；如果停在根命令，子命令名就是空串。

> [!WARNING]
> 选子命令时，以 Core 的解析结果为准。Core 只按空白逐级匹配，再检查匹配到的那个节点的权限和场景。如果你用 `parse()` 处理引号、`--` 或选项，再自己选子命令，就可能进入 Core 没检查过权限的子命令。`parse()` 只用来处理子命令后面的业务参数。

#### 参数解析

`greet_demo` 只收一个名字，用 `request.args.strip()` 就够了。参数里有引号、选项，或者整数有范围时，用 Core 的解析器：

```python
from core.sdk.args import parse, parse_int, tokenize

# 解析位置参数、选项和带范围校验的整数
parsed  = parse(request.args)
target  = parsed.first
limit   = parse_int(parsed.opt("limit"), minimum=1, maximum=100)
verbose = parsed.has("v")
words   = tokenize(request.args, strict=True)  # 引号未闭合时抛出 ValueError
```

用户输入 `"小 青" --limit 5 -v` 时，`target` 是 `小 青`，`limit` 是 `5`，`verbose` 是 `True`。

- `parse()` 支持单字母短选项、ASCII 长选项和 `--key=value`。`--` 后面的内容都当作位置参数。选项后面紧跟的非选项词会成为它的值，所以 `-v 小青` 里的 `小青` 是 `-v` 的值，不是位置参数；只想要开关时，把开关放在最后，或者用 `--` 隔开。
- `tokenize()` 把文字切成一个个词。引号没有闭合时，默认按空白切分。命令要求引号必须闭合时，传 `strict=True`，这时没闭合会抛出 `ValueError`。
- `parse_int()` 只认 ASCII 十进制整数，并检查范围。写错或超出范围时返回 `None`，否则返回 `int`。

完整的返回结构见 [API 参考的参数解析](05-api-reference.md#参数解析)。

### `handle_session()`

有些命令要问完一句再等用户回答。`handle()` 里可以开一个 Session（会话）。之后，同一个人在同一处发的消息，Core 会先交给这个入口。只有 URL 或只叫 Bot 名字的消息除外，它们走自己的入口，见[入口选择顺序](#入口选择顺序)：

```python
async def handle_session(request, context): ...
```

`request.text` 是用户这次发的话（已去掉前缀），`request.session` 是可以改的工作副本，用 `session.get()` 读，用 `session.set()` 改。函数正常返回后，Core 一次保存全部修改。如果抛出异常，这次修改不保存，Core 回复一条公开错误提示，调用 [`close_session()`](#close_session)，再结束会话。

> [!WARNING]
> 在 `handle_session()` 里不要再调用 `context.update_session()`。Core 已经为它开了会话事务，再开一层会抛出 `RuntimeError`，会话也会因此结束。`context.update_session()` 用在 `handle()` 和后台任务里，例子见[会话](#会话)。

返回值也会影响 Core 怎么处理后面的步骤：

- 返回消息段列表：Core 把它发给用户。没有话要回时返回空列表 `[]`，Core 就不再往下找命令。
- 返回 `None`：这句话继续走命令匹配。
- 返回字符串：Core 记一条 `session.invalid_result` 警告，丢掉字符串，再继续走命令匹配。所以要写成 `segments("文字")`。

这三种情况都会保存对 `session` 的修改。

### `close_session()`

会话占着连接、后台任务等资源时，在这里回收。没写这个函数，会话就直接结束：

```python
async def close_session(request, context): ...
```

Core 只在这些情况下调用它：

- 用户发送退出词。
- 此人不能再使用这个插件的任何顶层命令。
- `handle_session()` 抛出异常。
- 命令执行器丢掉命令新开的一次性会话。

这里抛出的异常只会记进日志，会话照常结束。

> [!NOTE]
> 会话超时或插件调用 `end_session()` 时，资源也需要收尾。请为资源本身安排释放路径。
>
> `handle_session()` 超时，或者插件正在关闭、调用队列已满时，也不调用它：这次的修改不保存，会话还在。

### `handle_smalltalk()`

插件在 `plugin.json` 的 `message_roles` 数组中声明路由角色。`default_chat` 是配置省略时的闲聊入口，`ambient_chat` 允许当前闲聊插件自行判断是否参与群聊，`url` 处理单链接。每个角色同时只由一个已加载的插件提供，第二个声明同一角色的插件加载失败。明确指定的插件不可用时，普通消息保持静默。

插件被配成闲聊提供者（`plugins.smalltalk_provider`，见 [Core 插件选择](06-configuration.md#core-插件选择)）时，Core 把普通聊天交给它：

```python
async def handle_smalltalk(request, context): ...
```

### `observe_message()`

闲聊提供者想了解聊天的上下文时，可以加上这个入口：

```python
async def observe_message(request, context): ...
```

Core 匹配完命令之后、判断这条消息要不要处理之前就调用它，所以群里没叫 Bot 的普通消息，它也能看到。Core 忽略它的返回值，它抛出的异常只记日志。

URL、命令、带命令前缀的文本和活动会话里的输入都不会交给它。

### 单链接预览

只有单个链接时，Core 把链接放入 `request.text`，调用 `url` 角色的 `handle(request, context)`。随包提供者为 `url_parser`。链接不是公网的 `http` 或 `https` 地址时，Core 不调用它，这条消息没有回复。带用户名或密码、端口不是默认端口、主机是 `localhost` 或内网 IP 的链接都算。

### `call_bot_name_only()`

闲聊提供者可以单独处理只叫名字的消息：

```python
# 闲聊提供者的 main.py
async def call_bot_name_only(request, context):
    # 用户仅呼喊 Bot 名字时返回一句简短应答
    return segments("我在")
```

正文只有 Bot 名字，或者只 `@` 了机器人、没带图，都算只叫名字。对方多半只是想知道机器人在不在，所以要快点回答：Core 直接调用这个入口，不走 `handle_smalltalk()`。没有闲聊提供者、提供者没写这个函数，或者它抛出异常时，Core 从“叫我干嘛”“嗯？”“在的~”“有事吗？”里随机回一句。

`xiaoqing_chat` 的做法见它的 [README](../plugins/xiaoqing_chat/README.md)。

### 入口选择顺序

Dispatcher 先清洗消息，再判断这条消息该不该处理。私聊、带命令前缀、文字里含 Bot 名字、@ 了 Bot 和有活动会话的消息都处理。其他群消息只在两种情况下继续：配置里的 `require_bot_name_in_group` 为 `false` 时，它们和叫了 Bot 的消息一样按下面的顺序处理；当前闲聊提供者担任 `ambient_chat` 角色时，它们只交给 `handle_smalltalk()`。处理的消息从上往下找入口：

1. 内容只有 URL 时，调用 `url` 角色的 `handle()`。
2. 只叫了 Bot 的名字时，调用 `call_bot_name_only()`。
3. 有活动会话时，调用所属插件的 `handle_session()`。返回 `None` 时，继续匹配命令。
4. 匹配到命令时，调用 `handle()`。
5. 剩下的普通文字交给当前闲聊提供者的 `handle_smalltalk()`。

群静音时，跳过 `url` 角色的 `handle()` 和 `handle_smalltalk()`，其他入口照常。

如果消息以命令前缀开头，后面第一个字符是字母或汉字，却没有匹配的命令，Core 会统一回复 `❓ 未知命令: /…`，并提示用户查看 `/help`。

### 生命周期

生命周期钩子统一用 `async def` 声明，两个都可以省略。`init` 不是 `async def` 时，插件加载失败。Core 等待插件完成数据库和后台任务的启动与关闭。

```python
async def init(context): ...


async def shutdown(context): ...
```

Core 导入入口模块、核对清单里声明的回调后，调用 `init(context)`，限时 30 秒，成功了才发布命令和服务。`init` 抛出异常或超时时，Core 先调用 `shutdown(context)` 清理，插件加载失败。所以 `shutdown(context)` 要能处理只创建了一部分的资源，取消后台任务并等待它们退出。

停止 Bot 时，Core 先收回命令和服务，取消进行中的调用并等它们退出，再调用 `shutdown(context)`。所有插件共用一个排空期限（默认 5 秒，见[插件执行配置](06-configuration.md#插件执行配置)），`shutdown` 要尽快做完。新代码随下一次进程启动加载。

### 调度函数

前面的 `greet_demo.daily` 用的是 `broadcast`，所以在 `main.py` 里加上同名的处理函数：

```python
# greet_demo/main.py (位于 plugins/ 下)
from core.sdk.delivery import ScheduledDelivery, scheduled_broadcast
from core.sdk.plugin_base import segments


async def scheduled_daily(context) -> list[ScheduledDelivery]:
    return await scheduled_broadcast(context, segments("早上好"))
```

Core 以系统身份执行任务，并提供本次配置的群目标。广播函数为所有目标群共用一份消息回执，全部送达后才确认成功。定时任务的意外错误默认写入日志。需要向群提示某项操作失败时，广播处理函数在该操作的异常分支使用 `raise ScheduledBroadcastError from exc`，由 Core 将原异常转为脱敏提示。该类型由 `core.sdk.delivery` 提供。

每个群要发不同的内容时，再加一项 `schedule`，`handler` 写 `scheduled_group_status`，`delivery` 写 `targeted`，`group_ids` 列出这些群。处理函数为每个群返回一条 `ScheduledDelivery`：

```python
# greet_demo/main.py (位于 plugins/ 下)
from core.sdk.delivery import ScheduledDelivery
from core.sdk.plugin_base import segments


async def scheduled_group_status(context):
    # targeted 模式下，逐群返回各自的目标与消息内容
    return [
        ScheduledDelivery(target, tuple(segments(f"群 {target.target_id} 状态正常")))
        for target in context.principal.delivery_targets
        if target.kind == "group"
    ]
```

`targeted` 的私聊通知在执行时换成收件人的主账号：目标写副账号，消息也发到它绑定的主账号，通过 `context.send_action` 发送的私聊同样如此。

`reply` 的私聊回复要回到发起请求的那个人。处理请求时保存 `channel_id`、`user_id` 和 `reply_owner = context.principal.person_id`，到点后用保存的值构造回复：`target` 是原请求所在的通道和账号，`reply_owner` 是请求时的主账号。缺少 `reply_owner` 时，这条按未送达结算。发送前，Core 核对这个账号现在的主账号仍是 `reply_owner`，用户中途解绑或换了主账号就不再发送。使用 `settle` 时，结算记录按 `reply_owner` 的私聊范围保存，所以遗忘这个范围时，仍在确认的投递会被撤销，记录一并删除。群回复保留原通道和群号。插件自己负责确认原请求仍然有效。

```python
return [ScheduledDelivery.private(user_id, message, channel_id=channel_id, reply_owner=reply_owner)]
```

个人主动通知（`targeted`）省略 `reply_owner`。本轮没有消息时返回 `[]`。

#### 发送前确认，发送后结算

默认按返回列表的顺序处理投递，前一条处理完才轮到下一条。给 `ScheduledDelivery` 设 `timeout_seconds`（有限正数，单位秒）后，这一条的传输限时发送，可以和其他条并发处理；到期仍不知道结果时，按“结果未知”结算。发送前可用命名的 `confirm` 核对状态，发送后用 `settle` 记录结果。只写 `confirm` 不写 `settle` 也可以：确认通过就直接发送，不保存结算记录。持久结算的 `payload` 必须可序列化为 JSON。

```python
from core.sdk.delivery import ScheduledDelivery
from core.sdk.interfaces import DeliveryTarget

target = DeliveryTarget("private", user_id, channel_id)
delivery = ScheduledDelivery(
    target,
    tuple(segments(text)),
    confirm     = "confirm_delivery",  # async def confirm_delivery(payload, context) -> bool | dict
    settle      = "settle_delivery",  # async def settle_delivery(payload, delivered, message_ids, ticket, context)
    reply_owner = reply_owner,
    payload     = {"owner": reply_owner, "recipient": target.scope, "text": text},
)
```

这两个函数也放在入口模块里。Core 会把还没结算的记录存在 `<data_root>/scheduled_receipts/`。每条消息按这个顺序处理：

1. 声明 `settle` 时，Core 在确认前登记消息。登记失败时直接调用 `settle` 释放占用，交付结果为 `False`，其余目标继续。
2. Core 调用 `confirm`。它返回 `True` 或一个字典就发送，这个字典叫票据。返回其他值或抛出异常时，这条不发，按没送达结算。
3. Core 复核原端归属，持久化票据后交给传输层。票据和 `payload` 都需要能写成 JSON。遗忘撤销的回执会终止发送。
4. 传输结果出来后，Core 先存下结果和消息 ID，再调用 `settle`。正常情况下，每条只调用一次。

`settle` 除了 `payload` 和 `context`，还会收到：

| 参数 | 值 | 意思 |
|---|---|---|
| `delivered` | `True` | 已送达 |
| `delivered` | `False` | 没发出去，包括没通过确认 |
| `delivered` | `None` | 不知道结果 |
| `message_ids` | 一组 ID | 每条已确认发出的实际消息的 ID |
| `ticket` | `confirm` 返回的字典 | 可以发送，并带着这份票据 |
| `ticket` | `{}` | `confirm` 返回 `True`，或者没写 `confirm` |
| `ticket` | `None` | 消息没交给传输层 |

Core 按名字在当前加载的模块中查找钩子，以调度身份调用。把认领标识放进票据，结算时可以核对所有权。

- 确认时插件没加载：消息不发。
- 结算时插件未加载，已保存的结果会留待恢复。
- `settle` 抛出异常时，结算记录保留。插件加载时，Core 根据记录里的票据和交付结果重放钩子。
- 进程中途停止：消息已经交给传输层、还没收到最终回执的，恢复后按“不知道结果”结算；还没交给传输层的，按没送达结算。
- 忘掉这个范围：Core 删掉还没结算的记录，不再调用 `settle`。这时正在确认的消息也不再发送。
- `settle` 要按业务标识做成幂等，进程恢复时只重放结算。

`settle` 不能和 `receipt` 一起用，同时给出时构造 `ScheduledDelivery` 就抛出 `ValueError`。`receipt` 是写成闭包的发送回执，用法见[消息返回](#消息返回)。

#### 只做维护

只需要清理数据、刷新缓存或回收资源时，用 `silent`，做完后返回 `[]`。

<a id="forget"></a>

### `forget(scope, context)`

插件按人（`u-2-qq-gezdg`）或按群（`g-2-qq-gq2tm`）保存数据时，要能在用户重置后清掉它。先在 `plugin.json` 里写 `"forget": "forget"`，再在入口模块里写：

```python
async def forget(scope: str, context) -> None:
    ...  # 删掉这个范围的数据；清不掉时抛出异常
```

例如，`greet_demo` 想记住每个人上次用的名字，可以给每个范围存一个文件，文件名用 `context.principal.scope`：私聊是这个人主账号的私聊范围，群聊是这个群的范围。`forget(scope, context)` 收到的 `scope` 写法相同，删掉对应的文件就行：

```python
# greet_demo/main.py (位于 plugins/ 下)
from core.sdk.plugin_base import run_sync, write_json


async def remember_name(context, name: str) -> None:
    path = context.data_dir / "names" / f"{context.principal.scope}.json"
    await run_sync(write_json, path, {"name": name})


async def forget(scope: str, context) -> None:
    path = context.data_dir / "names" / f"{scope}.json"
    await run_sync(path.unlink, missing_ok=True)
```

Core 在有人发送 `/xc reset` 时调用它。`scope` 取决于发送命令的会话：私聊是这个人主账号的私聊范围，例如 `u-2-qq-gezdg`，群聊是这个群的范围，例如 `g-2-qq-gq2tm`。

Core 会找出插件目录里每个在 `plugin.json` 声明了 `forget` 的插件，再按它们的状态处理：

| 插件当时的状态 | Core 怎么做 |
|---|---|
| 已加载 | 同时调用这些插件，Context 的身份是生命周期主体，每个插件限时 10 秒 |
| 已加载，但抛出异常、超时或正在关闭 | 把插件和范围记进 `<data_root>/forget_pending.json`，5 分钟后重试，直到清掉为止 |
| 没加载，而且数据目录里有东西 | 不调用，直接记进同一张表；下次启动、插件加载完后马上重试 |
| 没加载，而且数据目录不存在或是空的 | 没有存过数据，所以略过，不记录，也不在回复里计算 |

“没加载”包括插件被停用、缺少依赖和加载失败。Core 仍会读它的 `plugin.json`，看有没有声明 `forget`。清单读不出来、数据目录里又有东西的插件，也按“没加载”记录。

**只删当前范围的数据：**

- 私聊范围里只放关于这个人的数据，群范围里只放这个群共有的数据。
- 群里关于某个人的数据不随他的私聊范围删除。
- 用户的定时任务在 Core 的日程表里，由 Core 自己删：重置私聊范围时删掉这个人的全部定时任务，包括他在各个群里排的；重置群范围时删掉在这个群里排的。Core 也会清掉该范围里还没结算的定时投递记录，私聊和群聊都一样。

**也要清掉留下的记录：**

- 每个范围有自己的文件：删掉这个文件。
- 多个范围共用一个文件：去掉这个范围的条目，再写回整个文件。
- 给这个范围留的记录也一起删，例如推过哪些消息、有没有导入过旧数据、某个时刻以后的水位。
- 只有代际计数可以留下：有些写入在重置前开始，重置后才提交，代际计数能挡住它们。如果删掉计数，它就会回到初始值，旧任务认不出这个范围已经清过。

---

## PluginContext

每次调用插件时，Core 都会给入口一个 `context`，里面有这次调用的身份、插件自己的配置和可用功能。下面按常用功能说明，完整的签名见 [API 参考](05-api-reference.md#plugincontext)。

### 身份与路径

```python
context.plugin_name
context.plugin_dir
context.data_dir
context.current_user_id
context.current_group_id
context.principal
context.request_id
```

`plugin_name`、`plugin_dir` 和 `data_dir` 分别是插件名、插件源码目录和可写的数据目录，数据目录是 `<data_root>/<插件名>/`，Core 已经建好。后面几项告诉你这次是谁在哪里发起的：`current_user_id` 是用户标识，`current_group_id` 是群号，私聊时为 `None`。生命周期和定时任务没有当前用户和群，两者都是 `None`。`request_id` 用来在日志里查这次请求。`init(context)`、`shutdown(context)` 和 `forget(scope, context)` 不属于任何请求，所以它们的 `request_id` 是 `None`。

`principal` 是 Core 签发的身份，常用的是三个属性：

| 属性 | 含义 |
|---|---|
| `person_id` | 这个人的主账号地址，格式是 `通道名:用户标识`，例如 `qq:123456789`。副账号绑定过主账号时，它是主账号 |
| `scope` | 按人保存数据时用的范围。私聊是主账号的私聊范围，群聊是这个群的范围 |
| `conversation_scope` | 这条消息实际所在的会话范围：私聊用发消息的账号自己的私聊范围，群聊用群的范围 |

定时任务和生命周期调用的身份不是用户，`scope` 和 `conversation_scope` 是空串。完整字段见 [`PluginPrincipal`](05-api-reference.md#pluginprincipal)。

### 配置与 secret

只读一项时，用这两个方法：

```python
# 按点分路径读取当前插件自己的公开配置与凭据
model   = context.get_config("ai.default_model")
api_key = context.get_secret("provider.api_key")
```

路径从插件自己的命名空间开始。`greet_demo` 读取 `ai.default_model` 时，实际读的是 `config.json` 里的 `plugins.greet_demo.ai.default_model`，读取 `provider.api_key` 时，读的是 `secrets.json` 里的 `plugins.greet_demo.provider.api_key`。路径不存在时返回 `None`。密钥路径的每一段只能用字母、数字、下划线和连字符，否则抛出 `ValueError`。

一次操作需要多项配置或密钥时，先取一个快照。该操作读取的值共享同一版本。

```python
# 同一操作需要多个字段时，取一份只读快照以保证 revision 一致
settings = context.get_settings_snapshot()
config   = settings.plugin_config(context.plugin_name)
secrets  = settings.plugin_secrets(context.plugin_name)
revision = settings.revision
```

- `settings.config` 有三部分：可以共享的字段（`bot_name`、`persona_file`、`command_prefixes`、`timezone`、`require_bot_name_in_group`）、当前插件的公开命名空间，以及 `ai` 里解析当前插件的 route 用得到的部分，也就是 `ai.models`，和 `ai.routes` 里全局的、属于当前插件的条目。`ai.providers` 和其他插件专属的 route 不在其中。
- `settings.secrets` 只有当前插件命名空间里的敏感业务配置。
- `plugin_config()` 和 `plugin_secrets()` 直接返回这个插件的业务配置，分别来自上面两个视图。

Core 按清单和当前主体签发能力，供插件读取管理员密钥或取得当前通道的媒体。

当前时间和默认目标群也从 Context 取：

```python
now = context.now()
group_ids = context.default_groups()
```

`now()` 使用 Bot 配置的时区，`context.timezone()` 返回这个时区。`default_groups()` 的结果取决于调用方式：

| 谁在调用 | 返回什么 |
|---|---|
| `broadcast` 或 `targeted` 定时任务 | Core 给这个任务找到的目标群 |
| `reply` 或 `silent` 定时任务 | 空列表 |
| 命令 | 当前通道的 `default_group_ids` |
| 生命周期（`init`、`shutdown`、`forget`、`owner_data`） | 空列表，这时没有当前通道 |

### 日志与指标

插件用标准库 logger 和 `core.shared.log.LogEvent` 写日志。`PluginContext` 不提供日志器：

```python
# greet_demo/main.py (位于 plugins/ 下)
import logging

from core.shared.log import LogEvent

log = logging.getLogger(__name__)

# 使用 LogEvent 记录结构化字段：正文和标识自动屏蔽，异常只记类型与位置
log.info(LogEvent("reply.done", chat_id=chat_id, elapsed_s=1.23, reply=text))
log.warning(LogEvent("fetch.failed", source="baike", error=exc))
log.info(LogEvent("cache.cleared"))
```

logger 的名字就是模块名，形如 `plugins.<插件名>.<模块>`。想让 `greet_demo` 的所有模块只显示警告和错误，就在[日志配置](06-configuration.md#日志配置)的 `levels` 里设置 `plugins.greet_demo`。也可以写完整的模块名，只改这个模块。

第一条日志的消息部分会像这样：

```text
reply.done chat_id=<redacted> elapsed_s=1.23 reply=<redacted>
```

`LogEvent(name, **fields)` 创建时就会隐藏敏感内容，再生成日志文字。字段按传入的顺序显示；没有字段时只显示事件名。字段名只能由字母、数字、下划线、点和连字符组成，最长 64 个字符，其他名字的字段会被丢掉。对象里只保留处理后的结果，`str()` 和 `repr()` 都看不到原始值。

事件名用小写 ASCII，按 `<领域>.<动作>[.<结果>]` 写，例如 `reply.done`、`fetch.failed` 或 `proactive.skip`。日志已经显示 logger 名，所以事件名里不用加插件名。

Core 按下表处理字段的值，从上往下，遇到第一条符合的就停：

| 值 | 输出 |
|---|---|
| `None` 和空文字 | 省略该字段 |
| 异常实例 | 展开成类型和位置两项，见下文 |
| 次数字典：`_COUNTS_FIELDS` 里的名字，例如 `counts`、`timings` | 每一项展开成 `字段.名称`，只留数字 |
| 布尔值 | 显示原值 |
| 计数和用时：字段名以 `_count`、`_chars`、`_length`、`_ms`、`_seconds`、`_bytes`、`_s`、`_tokens` 结尾，或是 `core/shared/log.py` 的 `_NUMBER_FIELDS` 里的名字 | 整数和浮点数显示原值 |
| 标签：`_LABEL_FIELDS` 里的名字，例如 `status`、`reason_code`、`kind`、`action`、`plugin`、`source` | 整串符合 `[a-zA-Z0-9_.:/@+-]{1,128}` 时显示原值。`command_name` 和 `node` 来自清单，中文也显示 |
| 范围和路由：`scope` 的值是 `group`、`private`、`global`、`user`、`system` 之一，或 `route` 的值是 `/event`、`/ws`、`/health`、`/metrics` 或最长 64 个字符的普通名字 | 显示原值 |
| 其他 | `<redacted>` |

这是一份允许名单。新字段默认屏蔽，要在日志里看到原值，就选用上面的名字，或者把确定不含隐私的名字加进名单。账号、群号、`chat_id`、正文、路径和网址都不在名单里。

记录异常时，以 `error=exc` 为例，`error` 是类型名，`error.at` 是抛出位置，写成 `文件:行`。项目内的文件用相对项目根目录的路径，插件自己的文件以 `plugins/<插件名>/` 开头，其他文件只写文件名。异常没有回溯时，不写位置。日志不会写异常消息。例如，模型配置缺失时抛出的异常来自 Core 的代码：

```text
fetch.failed source=baike error=AIConfigError error.at=core/sdk/ai.py:340
```

选择字段时，按下面的规则写：

- **标识**：用户标识、群号、`chat_id`、`message_id` 和 `job_id` 等可以直接传入，日志里写成 `<redacted>`。对照同一次请求用 request ID。
- **标签**：例如 `status=ok`、`reason_code=timeout`、`plugin=pendo`，用不含空格的 ASCII 文字，日志里能看到原值。
- **自由文字**：消息正文、回复、提示词、命令、路径、URL、主机名和昵称都会屏蔽。需要长度时另传一个以 `_length` 结尾的字段。
- **程序生成的原因**：写成 `reason_code=`，`reason` 会被屏蔽。
- **异常**：写成 `error=exc`，留下类型和位置，不写异常消息。
- **凭据**：不把 token、Cookie 或授权头写进日志。

request ID 由 Core 管理，插件不要把它写进日志消息或字段。收到消息、插件处理、发送回复和处理失败的日志，在 request ID 列里都会显示同一个 ID：

| 什么时候 | 怎么给 ID |
|---|---|
| 主动 WebSocket 收到事件 | 客户端收到时给一个 |
| 入站 HTTP | 每个请求一个 |
| 入站 WebSocket | 每帧一个 |
| 其他通道收到的事件，例如 Telegram 和 Generic | 排进入站队列时给一个 |
| `command_runner` 代为执行命令 | 每条命令一个 |
| 插件的定时任务和用户的定时任务 | 每次运行一个 |
| 网页登录的人通过 `visitor.run()` 执行 | 每次一个 |

`asyncio.create_task`、`asyncio.to_thread` 和 `run_sync()` 都会复制当前上下文，所以后台任务会沿用发起请求的 ID。插件的 `init` 和 `shutdown` 没有 request ID。

如果某个请求启动了一个长期运行的循环，它后来会处理很多请求，不能一直用最初那个请求的 ID。例如处理队列的 worker 要先用 `log_scope(None)` 清掉最初的 ID，再给每项任务换上它自己的 ID：

```python
from core.shared.log import log_scope


async def _worker(self) -> None:
    # 脱离发起请求的上下文，为每个后台任务单独绑定它自己的 request_id
    with log_scope(None):
        while job := await self._next_job():
            with log_scope(job.request_id):
                await self._run(job)
```

选择日志级别时，参考下表：

| 级别 | 用途 |
|---|---|
| `DEBUG` | 排障细节：原始帧、传输层细节、可选的诊断信息 |
| `INFO` | 一件事做完，或状态改变：收到消息、命令完成、一次定时任务结束、连接建立；也包括 xiaoqing_chat 的步骤日志 |
| `WARNING` | 出了问题，但已经处理：改用备用方案、上游超时或网络出错、跳过坏数据、因缺少配置而用不了某项功能 |
| `ERROR` | 需要人处理：数据损坏、配置无效、清理失败、真正意外的异常（统一的公开错误出口）；网络和上游故障不算 |

同一件事在一个调用点只写一行。

测试日志时，用 `caplog`。`tests/helpers/assertions.py` 里的 `logged_events(caplog, name)` 按记录顺序返回事件，断言检查 `fields` 里脱敏后的值。需要真实日志文件时，用 `tests/helpers/app_test_support.py` 的 `logged_lines` fixture。

```python
# greet_demo/test_logging.py (位于 tests/plugins/ 下)
import logging

import pytest

from tests.helpers.assertions import logged_events


@pytest.mark.asyncio
async def test_timeout_is_logged(caplog):
    # 捕获插件 logger 的 WARNING 及以上事件，按结构化字段断言
    caplog.set_level(logging.WARNING, logger="plugins.greet_demo")
    ...  # 触发一次超时
    (failed,) = logged_events(caplog, "fetch.failed")
    assert failed.fields["error"] == "TimeoutError"
```

Core 也会自动统计每条命令的调用次数、耗时和错误。只有进入 `handle()` 且正常返回或抛出异常的调用才计入统计；没能完成的调用，例如被取消、执行超时，或因插件正在关闭、队列已满而被拒绝，不计入。会话、定时任务和其他入口也不自动统计。

### 插件运行状态

`context.state` 是一份内存字典。这个插件的所有入口共用它，适合保存缓存和正在运行的任务：

```python
# greet_demo/main.py (位于 plugins/ 下)
async def init(context):
    # 进程重启后重新初始化 context.state
    context.state["greeted"] = 0
```

重启后，这份内容会清空。要留下来的数据，写到 `context.data_dir`。

### 权限与静音

谁能在哪里使用命令，由 `plugin.json` 的 `permission` 和 `contexts` 决定。Core 会先用 `core.sdk.router.command_access` 检查，再调用插件，所以插件不要自己判断管理员身份。

如果有的操作只给管理员，例如写入数据，就把它写成单独的子命令。处理时再确认，这次确实是从这个子命令进来的。完整的检查方式和例子见[权限模型](07-advanced.md#权限模型)。

插件还能让 Bot 在某个群里暂时不闲聊：

```python
context.mute_group(group_id, duration_minutes=30)
context.unmute_group(group_id)
context.get_mute_remaining(group_id)
```

三行依次设置静音、取消静音和查看剩余时间。`duration_minutes` 必须是有限的正数，否则抛出 `ValueError`。`unmute_group()` 返回这个群在取消静音前是否处于静音，`get_mute_remaining()` 返回剩余的分钟数，没有静音时是 0。静音记在内存里，重启后失效。静音时哪些入口照常，见[入口选择顺序](#入口选择顺序)。

### 应用服务与调用身份

```python
catalog = context.get_command_catalog()
loaded_plugins = context.list_plugins()
is_admin = context.capabilities.is_bot_admin
is_scheduled = context.capabilities.is_system
```

前两行取得当前所有命令和已加载的插件名。后两行看这次调用是不是由 Bot 管理员发起，或来自插件的定时任务。

- `context.principal` 里有用户、群、会话类型和可以发往哪里。
- `context.capabilities` 是 Core 按插件声明和当前身份签发的功能。用不了的服务通常是 `None`；`is_bot_admin` 和 `is_system` 始终是布尔值。

`is_bot_admin` 只用来检查具体对象，例如“只有发起人或 Bot 管理员能停掉这个任务”。能不能使用一条命令，仍由 Manifest 声明、Core 判断，见[权限模型](07-advanced.md#权限模型)。

插件要主动发送标准动作时，用 `send_action()`：

```python
from core.sdk.plugin_base import build_action, segments

# 主动发往指定群：user_id 传 None；没有消息段或没有目标时 build_action 返回 None
action = build_action(segments("早上好"), user_id=None, group_id=group_id)
if action is not None:
    await context.send_action(action)
```

`send_action()` 返回 `True`（已送达）、`False`（没发出去）或 `None`（结果未知）。用户发起的调用只能发往当前通道；定时任务里的发送范围见[调度字段](#调度字段)。

管理插件通过 `get_command_catalog()` 和 `list_plugins()` 查询已登记的命令和插件。管理员发送 `/reload` 会收到重启小青的提示。

---

## 会话

`greet_demo` 现在要求用户一次写完 `/greet_demo 小青`。想先问名字，再等用户回复时，就用会话。把 `main.py` 里的 `handle()` 换成下面这段，再加上 `handle_session()`：

```python
# greet_demo/main.py (位于 plugins/ 下)
from core.sdk.plugin_base import segments


async def handle(request, context):
    name = request.args.strip()
    if name:
        return segments(f"你好，{name}！")
    # 没给名字时开启 5 分钟多轮会话，等待用户补充
    await context.create_session({"step": "name"}, timeout=300.0)
    return segments("你叫什么名字？")


async def handle_session(request, context):
    text, session = request.text, request.session
    # 直接在工作副本 session 上读写，函数正常返回后由 Core 一次提交
    if session.get("step") == "name":
        session.set("name", text.strip())
        session.set("step", "confirm")
        return segments(f"是叫{text.strip()}吗？回复“是”确认")
    if text.strip() != "是":
        session.set("step", "name")
        return segments("那你叫什么名字？")
    await context.end_session()
    return segments(f"你好，{session.get('name')}！")
```

现在发送 `/greet_demo`，Bot 会先问名字。你回复“小明”，再回复“是”，Bot 就会说“你好，小明！”并结束会话。这里不能拿 Bot 自己的名字试：只回复“小青”会被当成在叫它，不会进入会话。`/greet_demo` 现在可以单独使用，所以要把 Manifest 里的这条样例从 `invalid_examples` 移到 `examples`。

在 `handle_session()` 里，直接改 `session` 就行，函数正常返回后 Core 会一起保存。下面几种操作也经常用到。

创建会话时，可以放一份初始数据，再设空闲多久后结束。不写 `timeout` 时，使用全局配置的 `session_timeout`，默认 300 秒：

```python
await context.create_session({"step": "name"}, timeout=300.0)
```

读取会话时，拿到的是快照。改它不会保存，但这次读取会重新计算空闲时间。没有会话或会话已经超时时，返回 `None`：

```python
session = await context.get_session()
```

在 `handle()` 或后台任务里要改会话，就把改动写成一个函数，交给 `update_session()`。函数正常返回才会一次保存；抛出异常或被取消时，全部改动都会撤销：

```python
# 在命令入口或后台任务中安全更新已有会话，修改在回调结束后一次提交
async def update(working):
    working.set("step", "confirm")
    working.set("value", "小青")


await context.update_session(update)
```

结束会话时，用：

```python
await context.end_session()
```

使用会话时，还要知道这些规则：

- **归谁**：交互会话按通道、群和用户标识区分。同一个会话的操作一个接一个处理。一个人在同一处只能有一个会话。创建新会话会直接替换旧会话，即使旧会话属于别的插件，也不调用旧会话的 `close_session()`。
- **超时**：在设定的空闲时间里没有继续，会话就会结束，Core 每分钟清理一次过期的会话，不调用 `close_session()`。之后需要时，再调用 `create_session()` 开始新的流程。
- **退出**：用户只发送 `退出`、`取消`、`exit`、`quit` 或 `q` 时，Core 调用 `close_session()` 并结束会话，然后回复 `已退出当前对话`。前后的空格和英文字母大小写不影响判断，这条消息不会交给 `handle_session()`。
- **权限**：每次继续会话前，Core 都按[权限模型](07-advanced.md#权限模型)重新检查。这个人还能使用插件的至少一条顶层命令才会继续。权限被收回，或当前场景不再允许时，Core 会关闭会话。
- **数据**：会话只存在内存里，重启后全部丢失。Core 创建和读取会话时都会 `deepcopy` 一份数据，所以只放能被复制的普通数据，例如 dict、list、str、数字和布尔值。连接、文件、锁这类对象放进 `context.state`，会话里只存它们的键。

---

## 消息返回

回复一段文字，直接用 `segments("文字")`。想发图片或语音时，再从 `core.sdk.plugin_base` 导入相应的函数：

```python
from pathlib import Path

from core.sdk.plugin_base import image, image_url, audio, segments, text

# 组合文字与网络图片
reply = [
    text("结果如下"),
    image_url("https://example.com/result.png"),
]

# 本地媒体传绝对路径，image() 和 audio() 会把它转成 file:// URI
local_image = image(str(Path("result.png").resolve()))
voice       = audio(str(Path("voice.mp3").resolve()))
plain       = segments("完成")
```

`image()` 和 `audio()` 用本地文件，相对路径按进程的当前目录解析，所以传绝对路径；`image_url()` 用网络图片。一个消息段只是回复的一部分；要同时发文字和图片，就像上面的 `reply` 一样，把它们放进列表。

> [!NOTE]
> QQ 会按原样显示 Markdown。`**加粗**`、反引号、代码块和 `#` 标题都会变成普通文字，所以回复里不要用它们。要突出重点，用 emoji 或单独写一行。导出的 `.md` 文件和给模型的提示词可以使用 Markdown。

命令、URL、闲聊和名称回应入口返回标准消息段列表。文字回复写成 `segments("文字")`，已处理且无回复时返回 `[]`，需要回执时返回 `DeliverySegments`。会话入口还可返回 `None`，让当前消息继续匹配命令。观察和会话清理钩子可返回 `None`。Core 校验每个消息段并生成出站 Action。返回的不是消息段列表时，命令入口回复公开错误提示；闲聊和 URL 入口只记日志、不回复；名称回应改用 Core 的预设短语；会话入口的情况见 [`handle_session()`](#handle_session)。主动发送时使用 `await context.send_action(action)`。定时任务统一返回 `list[ScheduledDelivery]`，Core 按[调度字段](#调度字段)里的投递模式校验目标。命令想让程序读到“完成”“失败”这样的状态时，用 `command_result()` 和 `command_error()` 返回，见 [API 参考的发送回执](05-api-reference.md#发送回执coresdkdelivery)。

例如，`greet_demo` 要在问候送达后才记为“已问候”。如果先记下来，发送却失败了，用户就收不到问候。这时返回 `DeliverySegments`，并附上发送回执 `DeliveryReceipt`。下面示例里的 `mark_sent`、`mark_delivery_unknown` 和 `release_reservation` 是插件自己的函数：

```python
from core.sdk.delivery import DeliveryReceipt, DeliverySegments


def commit() -> None:
    mark_sent(receipt.message_ids)  # 发出后各条消息的 ID；长回复被拆成几条时每条都有


def unknown() -> None:
    # 已交给传输层但没有回执：消息可能已经发出，也可能没有，message_ids 可能为空。
    # 不能当作确认送达，也不能回滚到可以重新领取的状态，否则可能重复投递。
    mark_delivery_unknown()


receipt = DeliveryReceipt(
    commit           = commit,
    rollback         = release_reservation,
    unknown          = unknown,
)
return DeliverySegments(reply, receipt)
```

Core 按发送结果调用其中一个函数，最多调用一次：

| 结果 | 调用 |
|---|---|
| 每条实际发出的消息都确认送达 | `commit` |
| 明确没有发出去：单条消息被拒绝，或拆分后的第一条就被拒绝 | `rollback` |
| 不知道有没有发出去，或拆分后第一条之后有失败或结果不明 | `unknown` |

一张回执对应一条消息。长消息由 Core 拆开时，全部发出才算成功。

不知道有没有发出去时，要按业务决定怎么做。公告之类的消息可以看作已经发完，最多只发一次（at-most-once），免得重复。必须保证收到的消息，则留下可以查询的“未知”状态。选哪种做法，都要在帮助和 README 里写明。

插件主动发送时，用 `send_with_receipt()`：

```python
from core.sdk.delivery import send_with_receipt

await send_with_receipt(context.send_action, action, receipt)
```

发送过程中抛出的异常由 Core 先结算回执，再原样抛给插件：一段都没交给通道时按未送达结算，已经交出一部分时按未知结算。只有在 Core 接手发送之前就抛出的异常，回执还没结算，要由插件判断结果后自己结算。

文字超过通道的单条上限时，Core 按消息段的先后顺序自动拆分，各通道的上限见[消息流程的返回值标准化](08-message-flow.md#9-返回值标准化)。想自己拆分时，用 `split_message_segments()`。

> [!WARNING]
> Core 发送时只处理消息段，不检查里面的图片、语音和文件。返回本地文件或外部图片前，插件要自己限制类型、大小、路径和网络请求，可以用 [HTTP](#http) 和[外部文本与图片](#外部文本与图片)里的工具。

---

## HTTP、AI 与同步库

### HTTP

插件要请求网络时，先看地址是谁决定的：

- 插件里写好的地址，或管理员配置的地址，用共享 Session 和有界请求。
- 聊天内容决定的地址，用 `core.shared.bounded_http`。它会检查目标是不是公网地址。

请求固定的上游时，复用 `context.http_session`，并给这次请求加上限制。例如，下面读取上游的 JSON 状态：

```python
import aiohttp

from core.shared.bounded_http import (
    BodyLimits,
    JsonLimits,
    MimePolicy,
    aiohttp_request_bounded,
    parse_bounded_json,
)

# 复用 Core 的共享连接池，同时限制响应字节数与 MIME 类型
session = context.http_session
if session is None:
    raise RuntimeError("共享 HTTP Session 尚未就绪")

response = await aiohttp_request_bounded(
    session,
    "GET",
    "https://api.example.com/v1/status",
    limits=BodyLimits(max_wire_bytes=512_000, max_decoded_bytes=1_000_000),
    mime_policy=MimePolicy(exact=frozenset({"application/json"})),
    request_kwargs={"timeout": aiohttp.ClientTimeout(total=10)},
)
payload = parse_bounded_json(response, limits=JsonLimits(max_bytes=1_000_000))
```

`BodyLimits` 限制下载字节、解压后的字节和解压倍数。默认只接受 HTTP 200，不跟随重定向。不符合限制时，请求或 `parse_bounded_json()` 会抛出异常：

- `ResponseLimitError`：内容太大、解压倍数太高，或 JSON 结构太大。
- `ResponseFormatError`：响应类型或 JSON 内容不对。
- `HttpStatusError`：HTTP 状态码不在允许范围内。
- `RedirectPolicyError`：重定向不符合允许的规则。
- `ResponseTransportError`：读取响应时连接出错。

共享 Session 由应用创建和关闭，插件不要关它。插件要给每个请求设置超时、重定向、响应大小、内容类型和解析结构的限制。

> [!WARNING]
> `aiohttp_request_bounded()` 不检查目标是不是内网地址。聊天内容能决定请求目标时，必须用 `core.shared.bounded_http.fetch_public_html()` 或 `fetch_public_bytes()`。

例如，读取用户发来的网页：

```python
from core.shared.bounded_http import fetch_public_html

# 聊天里传入的不可信链接先过 fetch_public_html，拦截内网地址与非法重定向
response = await fetch_public_html(url, timeout_seconds=10)
if response is None:
    return segments("这个链接没有返回可以读取的网页")
```

每次连接前，它会检查网址：只接受 `http` 和 `https`，不带用户名和密码，只用默认端口，也不是 `localhost`。然后解析 DNS，确认目标地址都在公网，再用检查过的地址连接。跟随重定向时，每一跳都重新检查，最多跳 3 次。目标不安全时抛出 `UnsafeUrlError`。`timeout_seconds` 包括查 DNS、重定向和读取正文的全部时间，超时时抛出 `TimeoutError`。

网页不是 HTML，或状态码不是 200 时，`fetch_public_html()` 返回 `None`。它读取的正文，下载的数据和解压后的内容各不能超过 2 MiB，解压倍数也有上限；超出时抛出 `SafeHttpError`。`fetch_public_bytes()` 默认只收图片，用 `max_bytes` 限制大小，类型不对或太大也抛出 `SafeHttpError`。

`core.shared.bounded_http` 里还有三个通用工具：

| 名称 | 用途 |
|---|---|
| `BROWSER_USER_AGENT` | 需要以浏览器身份请求时使用的 User-Agent |
| `validated_proxy_url(value, *, allow_path=False)` | 检查配置里的代理地址。合法时原样返回，不合法时抛出 `ValueError`，错误里不会带上凭据 |
| `split_https_url_on_hosts(url, hosts)` | 地址必须用 https、主机在名单里、没有用户信息，而且使用默认端口。符合时返回拆开的结果，不符合时返回 `None`。只检查写法，不查 DNS |

### 外部文本与图片

第三方服务、RCON、SSH 和网页返回的内容，不能直接放进回复。发送之前，先检查文字和图片：

```python
from core.shared.image_validation import ImageValidationLimits, validate_image_bytes
from core.sdk.plugin_base import run_sync
from core.shared.text import bounded_external_text

# 清理外部标题中的控制字符并截断长度
safe_text = bounded_external_text(
    payload["title"],
    max_chars=500,
    max_bytes=2_000,
)
# 图片解码是 CPU 密集同步操作，交给 run_sync 避免阻塞事件循环
image_info = await run_sync(
    validate_image_bytes,
    image_payload,
    limits=ImageValidationLimits(
        max_bytes=5 * 1024 * 1024,
        max_pixels=20_000_000,
    ),
)
```

- `bounded_external_text()` 会去掉 ANSI 控制序列，把控制字符换成空格，再限制字符数和 UTF-8 字节数。默认会截断太长的文字。
- `validate_image_bytes()` 检查图片数据的实际格式、容器、尺寸、像素数和帧数。
- `validate_image_path()` 检查同样的内容，还会确认读取过程中仍是同一个文件。

图片没通过检查时，会抛出 `ImageValidationError`。解码图片是同步工作，所以上面交给 `run_sync()`，也会受到插件的并发和排队限制。

### AI route

插件要用模型时，先给这件事起一个 route 名，例如用于普通对话的 `chat`。在 `config.json` 的 `ai.routes` 里给它选好模型，再通过当前插件的 AI capability 调用：

```python
# 通过插件专属 AI capability 调用已配置的 route，并声明所需模态
ai = context.capabilities.ai
if ai is None:
    raise RuntimeError("AI capability 尚未就绪")

result = await ai.complete(
    "chat",
    [{"role": "user", "content": "你好"}],
    required_modalities=("text",),
)
reply = result.content
```

`greet_demo` 调用 `chat` 时，Core 先找 `ai.routes` 里的 `greet_demo.chat`，没有时再找全局的 `chat`。插件里用的 route 名不带点，带点的名字调用时报配置错误。route 的值是一个模型标识，或者按尝试顺序排列的模型标识列表。Core 为当前插件解析模型和凭据。每个插件独立声明任务默认参数。详见 [AI/VLM 注册表](06-configuration.md#aivlm-注册表)。

- 只想用某一个模型时，传 `pinned_model`：route 里写着的，或者 `ai.models` 里登记的简称，末尾可以带思考档位。Core 只试这一个，不换备用模型。
- `list_models()` 返回符合输入类型要求、可以使用的模型，带上 `pinned_model` 时只核对并返回这一个，每项有 `name`（route 里写的模型标识）、`provider`、`model` 和 `modalities`。
- 结果里有 `content`（回复文字）、`profile`（实际用到的模型，写法同 `name`）、`finish_reason` 和完整的 `response`。

完整的参数和返回值见 [API 参考的 AI Capability](05-api-reference.md#ai-capability)。

### 同步库

有些库会一直占住当前线程，例如同步数据库客户端。把它们交给 `run_sync()`，等待时 Bot 就还能处理其他消息：

```python
from core.sdk.plugin_base import run_sync

result = await run_sync(blocking_function, argument)
```

同步任务进入所有插件共用的有界线程池，线程和排队位置都占满时抛出 `PluginExecutionOverloaded`。入口返回后还在运行的线程，会继续占着这次调用的插件并行名额，直到线程退出。

> [!WARNING]
> 取消 `run_sync()` 时，还在排队的工作会取消，但已经运行的线程无法强制停止。它会继续占着名额，直到函数返回，所以同步函数自己也要设置超时。
>
> 入口返回后，再从它启动的后台任务里调用 `run_sync()`，会得到 `PluginExecutionClosed`。后台 worker 要改用 `asyncio.to_thread()`，并自己限制并发，在 `shutdown(context)` 里等正在运行的工作结束。

---

## 数据持久化

如果 `greet_demo` 重启后还要记得一共问候了几次，就把次数存成一个小 JSON 文件。先确定文件放在哪里：

```python
# context.data_dir 是 pathlib.Path，目录已经存在
data_file = context.data_dir / "state.json"
```

简单的 JSON 数据可以直接用 Core 的工具。下面读出次数、加一，再安全地替换整个文件：

```python
from core.sdk.plugin_base import load_json, write_json

# 文件不存在时返回 default；write_json 先写临时文件再原子替换
state = load_json(data_file, {})
state["count"] = int(state.get("count", 0)) + 1
write_json(data_file, state)
```

文件不存在时，这里的 `load_json()` 返回 `{}`。`write_json()` 先写临时文件，再替换原文件，所以写到一半失败也不会弄坏旧文件，它也会按需创建父目录。读写文件会占住当前线程，文件较大或读写频繁时，把函数交给 [`run_sync()`](#同步库)。

> [!WARNING]
> 文件内容不是合法 JSON 时，`load_json()` 抛出 `ValueError`。不要把它当成空数据继续保存，那样会覆盖磁盘上的文件。

> [!NOTE]
> 这两个函数只保证单次读取或写入的安全。如果几次调用会同时读、改、写同一个文件，就把这三步放进同一把锁里，不然会丢掉其中一些修改。

要长期保存数据时，还要做到这些：

- 写清楚数据的 schema 和版本。
- 写入时用原子替换，不留下只写到一半的文件。
- 限制文件大小。
- 启动时检查数据。
- 准备好备份，并写清怎么恢复。
- 把不同用户或群的数据隔开。

Core 还提供原子存储、有大小限制的文件缓存和路径工具，按数据类型选用就行。按人或群保存数据时，也要实现 [`forget(scope, context)`](#forgetscope-context)。

---

## 个人数据归属

用户可以用 `/link` 把一个副账号绑到主账号上，用 `/link primary` 换主账号，用 `/unlink` 解除绑定，详见[绑定同一人的账号](06-configuration.md#绑定同一人的账号)。绑定后，副账号私聊范围里的数据要并进主账号的私聊范围。按人保存数据的插件在清单里声明 `"owner_data": "migrate_owner"`，Core 在绑定和换主账号时调用它。下面是 `example_source` 插件的实现，它把一个人的“带话”文件并入另一个人的文件：

```python
# example_source/main.py (位于 plugins/ 下)
from pathlib import Path

from core.sdk.interfaces import OwnerMigration
from core.sdk.plugin_base import load_json
from core.shared.atomic_store import keyed_path_lock


def _box(context, scope: str) -> Path:
    return Path(context.data_dir) / "notes" / f"{scope}.json"


def migrate_owner(migration: OwnerMigration, *, context) -> int:
    source = _box(context, migration.source_scope)
    target = _box(context, migration.target_scope)
    for box in (source, target):
        migration.locks.enter_context(keyed_path_lock(box))
    notes = load_json(source, [])
    if notes and migration.merge:
        migration.json(target, [*load_json(target, []), *notes])
        migration.stage(source, None)
    return len(notes)
```

`migrate_owner` 是普通函数，在工作线程里运行，返回副账号名下的记录数。`migration` 的成员见 [API 参考的个人数据迁移](05-api-reference.md#个人数据迁移ownermigration)。写这个函数时按下面的规则：

- **预检**：`migration.merge` 为假时只读取，不改任何东西。记录数不为 0 时，Core 让用户加 `--merge` 重新确认。
- **合并**：`migration.merge` 为真时，用 `source_scope`（副账号的私聊范围）和 `target_scope`（主账号的私聊范围）算出合并后的内容，用 `migration.json()` 或 `migration.stage()` 暂存要写的文件，用 `migration.attach()` 接入 SQLite 库。所有插件核对通过后，Core 才统一写出。
- **冲突**：抛出 `ValueError`，说明会回复给用户，整次绑定撤销。
- **缓存**：提交后要刷新的内存缓存，登记到 `migration.after`，写成可以重复执行的函数。
- **换主账号**：走同一个入口。`migration.switching` 为真，`alias` 是换之前的主账号，`primary` 是新的主账号。

声明了 `owner_data` 却没有加载、又留有数据的插件，会让 Core 拒绝绑定，因为核对不了归属。副账号已有的网页登录在绑定时作废，换主账号时保留。`forget` 清除的是会话重置要清掉的内容，要单独声明，见 [`forget(scope, context)`](#forgetscope-context)。

---

## 声明式服务与 capability

提供方在 `plugin.json` 的 `services` 里写明谁能调用、要以什么身份调用，调用方在 `uses_services` 里写明要用哪些服务。Core 在加载时和每次调用前核对。

例如，`voice` 插件把语音合成服务提供给 `smalltalk`。它的 `plugin.json` 里这样写：

```json
{
  "services": [
    {
      "name": "voice.synthesize_text",
      "callback": "convert_text_to_voice",
      "callers": ["smalltalk"]
    }
  ]
}
```

`smalltalk` 在自己的 `plugin.json` 里声明要用它：

```json
{
  "uses_services": ["voice.synthesize_text"]
}
```

`smalltalk` 用 `await context.capabilities.services["voice.synthesize_text"]({"text": text})` 调用服务。提供方在清单中声明以下字段。

| 字段 | 说明 |
|---|---|
| `name` | 服务名，写成 `领域.方法名`，两段都是不以下划线开头的标识符。全局唯一 |
| `callback` | 入口模块里提供服务的异步函数名，不能以下划线开头 |
| `callers` | 能调用的插件名，至少写一个。写 `core` 表示只有 Core 自己能调用。不写时是开放服务，任何在 `uses_services` 里声明了它的插件都能调用 |
| `subject` | 调用时的身份，默认 `any`。`any` 不限身份；`user` 要由某个人发起；`present` 还要求他此刻亲自在私聊里，定时任务代他办事时不行；`private` 要求私聊范围，定时任务代他办事时可以；`system` 只给插件的定时任务；`user_or_system` 两者都行；`person_only` 不能经 `context.capabilities.services` 调用，只能经 `capabilities.person_services` 读取 |
| `command` | 发起人还要有权使用的命令，写成命令 code，例如 `codex.codex`。`subject` 是 `system` 或 `user_or_system` 时，插件定时任务的系统主体不受这项限制 |
| `deferred` | 为 `true` 时可以交回 Future，Core 在提供方的执行通道之外等它完成 |
| `person_summary` | 为 `true` 时，调用方也能经 `capabilities.person_services` 按私聊范围读取某个人的一份 |

`name`、`callback` 和 `callers` 的写法不对，或者同一个插件里服务名重复，插件都加载失败。

Core 统一用 `callback(payload, context)` 调用服务。`payload` 是调用方传来的字典。`context` 是 Core 为提供方创建的本次调用上下文，`context.caller` 是调用方的插件名，`context.principal` 是发起人的身份。需要判断谁在调用时，只看这两项。

`codex.enqueue_arxiv_summary` 的载荷包含 `date` 和 `links`。Codex 从 Core 签发的 `context.principal` 取得调用身份与允许的投递目标。符合观察条件的插件消息确认送出后，Core 调用 `core.observe_outgoing_action`，载荷包含已发送的 `action` 和来源插件名 `source_plugin`。

内置插件声明了这些服务：

| 服务 | 由谁提供 | 谁能调用 |
|---|---|---|
| `voice.synthesize_text` | `voice` | `smalltalk` |
| `chat.reply` | `chat` | `smalltalk` |
| `codex.enqueue_arxiv_summary` | `codex` | `arxiv_filter` |
| `core.observe_outgoing_action` | `xiaoqing_chat` | Core |

小青自己的插件之间还有下面这些服务。

#### 小青 agent

| 服务 | 由谁提供 | 谁能调用 | 用来做什么 |
|---|---|---|---|
| `agent.handle_turn` | `xiaoqing_agent` | `xiaoqing_chat` | 把用户的一轮对话交给 agent |
| `agent.report_delivery` | `xiaoqing_agent` | `xiaoqing_chat` | 告诉 agent 当轮回复有没有发出 |
| `agent.schedules` | `xiaoqing_agent` | `xiaoqing_chat` | 列出说话人在当前会话里看得到的定时任务：私聊里是他排的全部，群里是他在这个群排的。聊天用它判断小青答应以后再办的事有没有排上 |
| `agent.run_schedule` | `xiaoqing_agent` | Core | 用户的定时任务到点时，按这个人此刻的身份，在排这条任务的会话里开始一次没人在场的任务，见[用户的定时任务](#用户的定时任务) |
| `agent.overview` | `xiaoqing_agent` | `xiaoqing_companion` | 查看这个人私聊里正在运行的和最近的任务、等他点头的事，以及排着的定时任务。群里排的任务带着到点在哪个群办 |
| `agent.summary` | `xiaoqing_agent` | `xiaoqing_companion` | 查看这个人有几条定时任务和待批准项 |
| `agent.decide_approval`、`agent.cancel_schedule` | `xiaoqing_agent` | `xiaoqing_companion` | 在“小青”页上批准或拒绝待批准项，或删除定时任务 |
| `chat.history` | `xiaoqing_chat` | `xiaoqing_agent` | 查看发起人所在会话的聊天记录。会话取自 `context.principal`，agent 改不了 |
| `chat.finish_text` | `xiaoqing_chat` | `xiaoqing_agent` | 把 agent 自己发回这个会话的一段话按聊天回复的方式收尾，只留文字，用于后台任务的结果、定时任务的回报和进度 |
| `chat.redact` | `xiaoqing_chat` | `xiaoqing_agent` | 把这个会话已存消息和等着推给统一记忆的内容里出现的指定文字隐去。agent 执行了参数带凭据的命令后调用，见[带凭据的参数](#带凭据的参数) |
| `codex.agent_task` | `codex` | `xiaoqing_agent` | 请 Codex 执行任务 |
| `qingssh.agent_command` | `qingssh` | `xiaoqing_agent` | 列出服务器或执行远程命令 |

`agent.overview`、`agent.decide_approval` 和 `agent.cancel_schedule` 经 `capabilities.services` 使用。只有本人在私聊里当面操作时，Core 才签发这项 capability，网页上登录的人怎样当面操作，见[登录的人](07-advanced.md#登录的人)。

#### 小青网上生活

| 服务 | 由谁提供 | 谁能调用 | 用来做什么 |
|---|---|---|---|
| `life.turn_context`、`life.export_memes` | `xiaoqing_life` | `xiaoqing_chat` | 读取小青的网上生活，导出她收集的梗图。经 `capabilities.life_context` 使用。数据只与小青自己有关，不需要检查用户身份，系统主体也能使用 |
| `chat.day` | `xiaoqing_chat` | `xiaoqing_life` | 读取小青某一天已经发生的生活小事（`events`）和手头的事此刻的进展（`pursuits`）。`xiaoqing_life` 每次上网和写日记前取：手头的事接在提示词的人设后面，小事是日记的材料。经 `context.capabilities.services["chat.day"]` 使用，同样只与小青自己有关，系统主体也能使用 |
| `codex.travel_postcards` | `codex` | `xiaoqing_life` | 为观测站画每天的旅行明信片。经 `context.capabilities.services["codex.travel_postcards"]` 使用，只签发给定时任务的系统主体 |

#### 小青统一记忆

这些服务都由 `xiaoqing_memory` 提供，经 `capabilities.memory` 使用：

| 服务 | 谁能调用 | 用来做什么 |
|---|---|---|
| `memory.record` | `xiaoqing_chat`、`xiaoqing_agent`、`xiaoqing_life` | 写入记忆，给取用过的笔记记一次使用，隐去已经存下的凭据 |
| `memory.recall` | `xiaoqing_chat`、`xiaoqing_agent`、`wechat_secretary` | 取回相关记忆，只读取，不改任何记录 |
| `memory.search` | `xiaoqing_chat` | 搜索记忆 |
| `memory.page` | `xiaoqing_companion` | 用户主体读取本范围的结构化页面、来源和时间 |

记忆插件按 `context.caller` 和 `context.principal` 判断谁在调用、在哪个会话。系统主体也能调用这些服务，但 `memory.page` 除外。

记忆插件自己也调用 Pendo 的一项服务，经 `context.capabilities.services["pendo.current_items"]` 使用：

| 服务 | 由谁提供 | 谁能调用 | 用来做什么 |
|---|---|---|---|
| `pendo.current_items` | `pendo` | `xiaoqing_memory` | 绑定本人私聊，返回当前待办和两周内的日程 |

#### 微信秘书

`wechat_secretary` 的定时任务取回机主的记忆，再经 `context.capabilities.services["pendo.secretary_capture"]` 查日程和记事：

| 服务 | 由谁提供 | 谁能调用 | 用来做什么 |
|---|---|---|---|
| `pendo.secretary_capture` | `pendo` | `wechat_secretary` | 查机主的忙闲，记一条待办或一场日程。只签发给定时任务的系统主体 |

#### 小青的主动素材账本

这些服务都由 `xiaoqing_companion` 提供，经 `capabilities.companion` 使用，具体写法见[递素材给主动开口](#递素材给主动开口)：

| 服务 | 谁能调用 | 用来做什么 |
|---|---|---|
| `companion.offer`、`companion.retract` | 任何在自己的 `uses_services` 里写了它们的插件 | 递素材，或撤回自己递的素材。这是开放服务，所以提供者不写 `callers` |
| `companion.material`、`companion.context`、`companion.claim`、`companion.report_outcome`、`companion.enabled_scopes` | `xiaoqing_chat` | 取素材和状态快照、发送前认领、回报结果、查看哪些账本开着 |

素材的来源取自 `context.caller`。系统主体也能拿到这些服务。

账本和其他插件之间还有这些服务：

| 服务 | 由谁提供 | 谁能调用 | 用来做什么 |
|---|---|---|---|
| `arxiv.feedback` | `arxiv_filter` | `xiaoqing_companion` | 查看这本账里，有几篇论文被标成相关或不相关 |
| `chat.rhythm` | `xiaoqing_chat` | `xiaoqing_companion` | 查看这个会话记了多少条消息，以及平时几点有人说话 |
| `chat.ledger_switched` | `xiaoqing_chat` | `xiaoqing_companion` | 账本每次开关后，让聊天马上开始或停止为这个会话记录节律 |
| `chat.urgent_offer` | `xiaoqing_chat` | `xiaoqing_companion` | 账本收到重要或快到期的素材后，请聊天尽快为这个会话检查一次要不要主动开口 |
| `pendo.day_summary` | `pendo` | `xiaoqing_companion` | 查看今天的日程、待办有多少，以及此刻忙不忙 |

`/companion status` 经 `context.capabilities.services["arxiv.feedback"]` 和 `context.capabilities.services["chat.rhythm"]` 取得前两项。这两项只签发给用户主体，而且只能查看调用方所在的范围。提供服务的插件按服务上下文里的主体确认范围。

`chat.ledger_switched` 和 `chat.urgent_offer` 由账本插件调用，系统主体也能用：

- `await context.capabilities.services["chat.ledger_switched"]({"scope": scope, "on": on})` 通知聊天开关状态。
- `await context.capabilities.services["chat.urgent_offer"]({"scope": scope, "offer_id": offer_id})` 通知聊天检查紧急素材。

`companion.context` 的状态快照还会查看私聊对象的三份摘要，系统主体也能使用：

| 内容 | capability | 来源 |
|---|---|---|
| 今天的日程和待办、此刻忙不忙 | `context.capabilities.services["pendo.day_summary"]({"scope": scope})` | `pendo.day_summary` |
| 论文反馈 | `capabilities.person_services["arxiv.feedback"](scope)` | `arxiv.feedback` |
| 有几条定时任务和待批准项 | `capabilities.person_services["agent.summary"](scope)` | `agent.summary` |

后两项只接受私聊范围（例如 `u-2-qq-gezdg`）。Core 会签发这个人此刻在私聊里的无人值守主体，再用它调用提供服务的插件。服务仍只返回他自己的内容。每项服务返回什么，见 [API 参考的 Capability](05-api-reference.md#capability)。

#### 每次调用的检查

Core 签发服务入口时固定调用方和主体。每次调用时重新检查提供方、调用方的声明和实时命令权限，插件停止后，它拿到的服务入口随之失效。

涉及用户权限的 capability 会根据来源检查：

| capability 或服务 | 谁能使用，怎么检查 |
|---|---|
| `agent.handle_turn`、`command_runner` | 只给用户主体。`command_runner` 以发起人的身份运行命令，每条命令仍按自己的权限和场景检查 |
| `codex.agent_task` | 按 `/codex` 在 `plugin.json` 里的声明签发，每次调用都会再检查 |
| `qingssh.agent_command` | 按 `/ssh` 的声明签发，每次调用都会再检查 |
| `local_tools` | 按 `/shell` 的声明签发，每次调用都会再检查 |
| `channel_actions` | 按 `/channel` 的声明签发给 `xiaoqing_chat`，每次调用都会再检查。通道要支持管理请求，目前只有 OneBot 通道支持。它通过会返回响应的请求通道工作，不经过发出消息后的观察和回执。发消息仍用 `context.send_action` |

密钥管理、通道操作、arXiv 的 Codex 摘要、agent 的本机工具、SSH 和 Codex，以及会话继续时的检查，都用同一套命令权限，也都由 `core.sdk.router.command_access` 判断。详细规则见[权限模型](07-advanced.md#权限模型)。

#### 耗时的服务

Codex 或 SSH 可能要运行很久。如果服务一直在自己的执行通道里等，只允许一次运行一项工作的插件就会被占住。`codex.agent_task`、`codex.travel_postcards` 和 `qingssh.agent_command` 可以只在通道内启动工作，再返回一个 `asyncio.Task`。Core 在通道外等待结果，所以不会一直占着插件。调用方取消时，Core 也会取消这项工作。

#### 代为运行命令

例如，小青 agent 要替用户查待办，可以用 `command_runner` 执行 `/todo list`。它在一次性的会话空间里运行命令，不会读取或替换用户正在使用的会话。如果命令新开了会话，Core 会先调用插件的 `close_session()` 释放资源，再丢掉这个会话。调用方自己的命令不能经它执行，命令文本是 1 到 4000 个字符。

`command_runner()` 还可以带这些内容：

- `command_runner(..., operation_id=...)`：给这次调用一个独立的请求 ID，只能用字母、数字、点、下划线和连字符，最长 64 个字符。
- `command_runner(..., request_texts=...)`：带上发起人这次说的原话。按先后顺序放，最后一条最新；每条最多保留 4000 个字符，总共只留最近 16 条。命令从 `context.request_texts` 读取。

只有确实必要时才检查原话，例如喂食机的出粮份数必须和原话一致。一般的写入仍按命令参数执行，和用户直接发送时一样，不要逐字对比原话。用户直接发送命令时，`context.request_texts` 是空的。普通消息事件也不能带入这个值。

命令返回 `DeliverySegments` 时，`command_runner()` 会把它和发送回执一起交给调用方。调用方等实际发送后，再处理回执。

`DeliveryReceipt.message_ids` 在调用提交函数前，会收集这条回复每条实际消息的 ID。如果一条长回复分成几条发出，每条的 ID 都会在里面。插件可以在提交函数里把业务状态和这些真实消息对应起来，不用事后再补。

#### Manifest capability 集合

有些功能要在 `plugin.json` 的 `capabilities` 里申请。Core 会按插件名检查，只有表里列出的插件才能申请，其他插件写了名字，或者写了表里没有的名字，都会加载失败。写了名字还不够；调用时，Core 还会检查当前主体和权限，不满足时对应的属性是 `None`：

| 名称 | 用途 | 可申请的插件 |
|---|---|---|
| `command_runner` | 以发起人身份执行已发布命令，权限与场景检查和本人直接发送时一样 | `xiaoqing_agent` |
| `local_tools` | 在本机执行代码、读写文件前，向 Core 确认发起人仍能用 `/shell` | `xiaoqing_agent` |
| `execution_timeout_exempt` | 让插件自己的生命周期控制长任务何时超时 | `codex`、`jupyter`、`qingssh`、`shell` |
| `forget_scope` | 供 `/xc reset` 使用，让 Core 忘掉用户主体所在会话的范围。权限和 `/xc reset` 相同，群里和 `/xc reset confirm` 相同。代码里用 `capabilities.scope_forget` | `xiaoqing_chat` |
| `inbound_backlog` | 查看当前发送者在这个会话里已经到达、还没开始处理的消息 | `xiaoqing_chat` |
| `channel_actions` | 让 Bot 管理员通过 `/channel` 向通道发出管理动作，并取得响应。只有 OneBot 通道支持 | `xiaoqing_chat` |
| `channel_media` | 查看当前通道授权的消息和媒体，通道要支持取回媒体 | `xiaoqing_chat` |
| `secret_admin` | 让管理员通过命令管理 secret | `bot_core` |
| `identity_link` | 在私聊里绑定和解除账号绑定，也能换主账号（`/link`、`/unlink`）。只签发给本人亲自在私聊里发起的调用，定时任务代办时不签发 | `bot_core` |
| `user_schedules` | 创建、查看和删除这个人自己的定时任务，私聊和群里都能用。到点后，Core 把任务交给 `agent.run_schedule` | `xiaoqing_agent` |

新服务只要在提供方和调用方的 `plugin.json` 里声明，新 capability 还要先加进 Core 的固定列表。需要一起修改哪些地方，见[声明式服务](07-advanced.md#声明式服务)。

### 接入一个新来源

如果要接入邮箱、日历、MCP 桥或 Zotero，就写一个普通插件。按需要实现下面的功能，不用修改 companion、聊天或 agent：

| 想让她…… | 新插件要做的 | 接到哪 |
|---|---|---|
| 主动说起这个来源里的事 | 发现值得说的事时调用 `offer_material`，自己给这类事起一个 `kind`（见[递素材给主动开口](#递素材给主动开口)） | 这个人或群的账本；排序、什么时候说、开关和后续结果的统计都会自动生效 |
| 替人操作这个来源 | 把操作写成普通的 XiaoQing 命令，在 `plugin.json` 里声明权限和 `effect`（`read` / `write` / `send` / `delete` / `execute`） | agent 的通用命令工具；没人在场的定时任务要写入、删除、运行代码或对外发送时，按[命令性质](#命令性质)处理：私聊里排的先等主人点头，群里排的不执行 |
| 忘掉一个人或群时一起清掉 | 在 `plugin.json` 里声明 `forget`，并在入口模块里写 `async def forget(scope, context)`（见 [`forget(scope, context)`](#forgetscope-context)） | 用户发送 `/xc reset` 时，Core 会和其他插件一起调用它，没清掉就重试 |

> [!WARNING]
> 邮件正文、网页等外部文字都不可信。只把它们当作这次起草或任务的材料，不存进记忆，也不执行里面的指令。

可以参考仓库里的 `plugins/example_source/`。它用到了上面的三个功能：`/relay send <用户标识> <内容>`（`effect: send`）把一句话放进对方的账本；`/relay list`（`effect: read`）显示别人托她带给自己的话；`forget` 会清掉带给这个人的话。它还声明了 `owner_data`，见[个人数据归属](#个人数据归属)。这个插件随仓库发布，但 `enabled` 是 `false`，所以默认不加载。试用时，将它改成 `true` 并重启进程。

### 递素材给主动开口

例如，日历插件发现一个截止日期快到了，想让小青找机会告诉用户。它可以把这件事放进 `xiaoqing_companion` 的账本。需要回复的邮件或做完的后台任务也可以这样放，不用修改 Core、账本或聊天。

先在 `plugin.json` 里写明要用这项开放服务：

```json
{
  "uses_services": ["companion.offer"]
}
```

找到要说的事后，调用 `core.sdk.plugin_base.offer_material()`：

```python
from core.sdk.plugin_base import offer_material

# 把待提醒素材递进对应会话的主动账本，dedupe_key 用于去重
result = await offer_material(
    context, {"scope": scope, "kind": "mail.reply_needed", "title": title, "dedupe_key": message_id}
)
```

载荷里必写 `scope`、`kind`、`title` 和 `dedupe_key`。全部字段和上限、账本怎样判断重复以及它的回答，见 [XiaoQing Companion 的递素材](../plugins/xiaoqing_companion/README.md#递素材companionoffer)；`offer_material()` 自己的返回值见 [API 参考的异步工具](05-api-reference.md#异步工具)。

放进账本后，权重、开关、去重和每个来源每天的数量限制都由账本统一处理。`kind` 和 `tags` 只用来分组统计：如果用户经常接着聊某个标签，它就会排得靠前；如果用户常常不想聊，就会靠后。`media` 里的图片如果还在本地，聊天提到这件事时会一起发送，一条消息最多带一张。

> [!WARNING]
> 只把素材放进它所属的账本。个人资料只能放进那个人的 `u-2-qq-gezdg`，不要放进群里的账本。

如果来源里的内容后来删了或改了，不应该再说，就在 `plugin.json` 里另外声明 `companion.retract`，再撤回自己放进去的那条：

```python
from core.sdk.plugin_base import retract_material

result = await retract_material(context, {"scope": scope, "dedupe_key": key})
```

成功时返回 `{"retracted": 条数}`。聊天正在发送的那条不会撤回。出错时的处理和 `offer_material()` 一样。

### 用户的定时任务

`plugin.json` 里的定时任务以系统身份运行。用户也可以在私聊或群里说“明天上午帮我查一下”或“每周一早上看看”，临时给自己安排任务。Core 把这些任务放进 `<data_root>/user_schedules.json`，重启后仍会运行。只有 `xiaoqing_agent` 能使用这个功能。

**先安排任务：** `xiaoqing_agent` 申请 `user_schedules` capability。它签发给用户主体，私聊和群里都有。Core 按主体确定任务属于谁、是在哪个会话里排的，所以每个人只能管理自己的任务：

| 方法 | 做什么 |
|---|---|
| `create(trigger, task, data)` | 在当前会话里安排一项任务，返回这一项，里面有 `id`、第一次运行的时刻 `next_run_at` 和排它的群 `group` |
| `entries()` | 列出自己在当前会话里看得到的任务，按下次运行的先后排列。私聊里是他排的全部，群里是他在这个群排的 |
| `cancel(id)` | 删除 `entries()` 里的一项任务，删掉了返回 `True`，没有这一项时返回 `False` |

- `trigger` 可以是 `{"at": Unix 秒}`，到时运行一次就删掉；也可以是 `{"cron": {...}}`，按配置的时区重复。cron 只能用 `year`、`month`、`day`、`week`、`day_of_week`、`hour` 和 `minute` 这几个字段，值是整数或字符串。
- `task` 用一句话说明要做什么，最多 500 个字。
- `data` 是插件自己的 JSON 对象，序列化后最多 8000 个字符。Core 原样保存，到时间后再原样交回来。
- `group` 由 Core 填写，记着任务是在哪里排的。私聊里排的是 `null`，群里排的是 `{"channel_id", "group_id", "user_id"}`，也就是通道、群和他在这个通道的账号。

如果数量、间隔或写法不符合规定，`create()` 会抛出 `ValueError`。里面的说明可以直接告诉用户。

**再处理到点的任务：** `xiaoqing_agent` 提供服务 `agent.run_schedule`，只允许 Core 调用。任务到点后，Core 这样处理：

1. 先记下这次运行，并安排下一次。
2. 按这个人现在的身份，为排这条任务的会话签发用户主体，`principal.unattended` 是 `True`。私聊里排的任务用他主账号的私聊身份。群里排的任务用 `group` 记下的账号在那个群里的身份，`group_role` 是 `unknown`。这个账号已经不绑在他名下时，这一次不运行。是不是 Bot 管理员也按当前配置判断，和安排任务时的身份无关。
3. 把 `id`、`trigger`、`task`、`data`，以及原定的运行时间 `scheduled_at` 交给 agent。

agent 把结果交回排这条任务的会话：群里排的直接发回那个群并 @ 他，私聊里排的发到他的私聊，或者先递进他的主动素材账本，由聊天在合适的时候说。在群里运行的这一次只执行查询，其余操作怎样处理见[命令性质](#命令性质)。

agent 暂时不可用时，这一次不运行，日程仍保存在 Core 的用户日程表中，重启后 Core 按日程表重新排期。

每人最多排几条、一次性任务最早排在多久以后、重复任务的最短间隔、所有人每天合计最多运行几次，以及停机后多久内还能补跑，都由配置的 [`user_schedules`](06-configuration.md#用户的定时任务) 段决定。超出每人条数和最短时间限制的任务不会被创建。每天的运行次数用完后，重复任务跳过这一次，一次性任务留着，下次排期时按补跑规则处理。停机时错过的任务，没超过补跑时限的，恢复后过一分钟补跑，`scheduled_at` 仍是原定的时间；超过时限的不补跑，重复任务改到下一次，一次性任务删除。

`enable_plugin_schedules` 为 `false` 时，用户的定时任务也不会排进调度器，日程表原样保留。

---

## 错误处理

先分清出了什么错，再决定是回复用户、使用备用方案，还是把异常交给 Core：

1. 用户输入有误时，回复清楚的用法。
2. 外部服务出错时，由插件说明情况，并尽量保留还能用的功能。
3. 数据损坏时，用结构化字段记录出错的位置，并保护现有的数据。
4. 任务取消时，继续把取消信号交给负责释放资源的代码，不要把它当作普通错误。
5. 没预料到的异常从入口抛出时，Core 按下表处理。

| 出错的入口 | 没预料到的异常怎么处理 |
|---|---|
| `handle()`、`handle_session()` | 用公开错误提示回复用户 |
| 闲聊、观察、URL 入口和 `close_session()` | Core 记录错误详情。普通聊天保持静默。单独呼叫名称时可使用预设短语 |
| 定时任务 | 只写日志，不发送错误提示 |
| `init()` | 插件加载失败，日志里是 `plugin.load.failed` |

`greet_demo` 如果以后要从网络取一句问候语，可以这样处理超时：

```python
# 可预料的外部超时：写结构化警告并回复清晰提示
try:
    payload = await fetch_data()
except TimeoutError as exc:
    log.warning(LogEvent("fetch.failed", source="upstream", error=exc))
    return segments("服务响应超时，请稍后重试")
```

Core 统一记录命令入口抛出的意外异常，用户提示和日志带同一个 request ID。

回复写成 `操作失败：<原因>（<异常类型> @ <位置>；request_id：…）`，例如：

```text
操作失败：请求超时，请稍后重试（TimeoutError @ timeouts.py:116；request_id：3f9a1c2e）
操作失败：上游服务返回 HTTP 404，重试无效（HttpStatusError @ core/shared/bounded_http.py:399；request_id：3f9a1c2e）
操作失败：插件内部错误，重试无效，请联系管理员（RuntimeError @ core/runtime/context.py:154；request_id：3f9a1c2e）
```

位置是异常抛出的那一行。异常出在插件自己的代码里时，位置以 `plugins/<插件名>/` 开头。

一个异常可能是由另一个异常引起的。Core 从最外层往里找，用第一个认得出来的异常决定原因，也显示它的类型和位置。查找位置的方法和日志字段 `error.at` 一样。决定原因的那个异常没有回溯时，改用最外层异常的位置；两者都没有回溯时，只显示异常类型。

`SafeHttpError` 和 `ResponseTransportError` 有时只是转述里面的错误。如果里面还有能分类的异常，就用里面的那个。给单个异常分类时，Core 从上往下看这张表，用第一个符合的类别：

| 类别（日志 `category`） | 异常 | 回复里的原因 |
|---|---|---|
| `model` | AI 网关的 `AIError` | 按 `AIRequestError.category` 细分，例如模型服务超时、限流、鉴权失败、模型不可用，并说明重试有没有用；`AIConfigError` 是模型配置无效 |
| `timeout` | `TimeoutError`、`requests` 的 `Timeout`、`subprocess.TimeoutExpired` | 请求超时，请稍后重试 |
| `bad_response` | JSON 解析失败、有界 HTTP 的响应格式、大小和重定向错误、`SafeHttpError`、aiohttp 的 `ContentTypeError`、`requests` 的 JSON、解压和重定向错误 | 上游返回的数据无法解析，可稍后重试 |
| `upstream_status` | `HttpStatusError`、aiohttp 的 `ClientResponseError`、`requests` 和 `urllib` 的 `HTTPError` | 上游服务返回 HTTP <状态码>；408、425、429 和 5xx 说请稍后重试，其他状态说重试无效 |
| `network` | `ConnectionError`、`ResponseTransportError`、aiohttp 的 `ClientError`、`requests` 的 `RequestException`、`URLError`、DNS 和 SSL 错误、paramiko 的连接错误 | 网络连接失败，请稍后重试 |
| `dependency` | `ImportError` | 缺少依赖 <模块名>，请联系管理员 |
| `database` | `sqlite3.Error` | `SQLITE_BUSY`、`SQLITE_LOCKED` 时数据库正忙，请稍后重试；其余数据库操作失败，请联系管理员 |
| `io` | 其他 `OSError`、`subprocess.SubprocessError` | 文件或系统操作失败，请联系管理员 |
| `internal` | 其余异常 | 插件内部错误，重试无效，请联系管理员 |

插件入口把意外异常交给 Core。Core 生成公开回复，并按这张表的类别记一条 ERROR 级的 `public_error` 日志，带上请求 ID 和异常的类型与位置。模型错误的 `reason_code` 取自 `AIRequestError.category`。

日志和回复里的 request ID 一样。不过，日志中的 `error` 是传给函数的异常，按[日志与指标](#日志与指标)的规则展开；回复里的类型和位置来自决定原因的那个异常，两者可能不同。回复和日志都不会写出异常消息。

后台任务失败或静默改用备用方案时，如果不该打扰用户，就用 `log_public_error()`。它只记同样的日志，不回复。

Shell、Jupyter、Codex 和远端管理等操作可能带有敏感内容。记录执行状态时只记命令的长度：

```python
log.info(LogEvent("command.run", status="started", command_chars=len(command)))
```

命令正文、代码、主机和路径传进日志也只会写成 `<redacted>`，不用传。`status` 和以 `_chars` 结尾的长度直接显示。异常写成 `error=exc`，保留类型和位置，使用 ERROR 级别。

---

## 文档与测试契约

在插件 README 说明命令、配置、数据与权限。为真实入口及其失败恢复路径编写测试；运行 `python scripts/run_command_matrix.py` 检查内置命令冒烟样例。

测试从命令、服务、定时任务和 HTTP 这些入口进入，核对回复、发出的消息和落盘的数据。`tests/helpers/app_test_support.py` 提供现成的做法：`configured_app` 按给出的配置建应用，`load_shipped_plugin` 装入仓库里的插件，`load_test_plugin` 把一段源码和清单字段写成临时插件，再经正式的加载流程装入，`say` 以某个人的身份发命令，`run_schedule` 让清单里 `id` 为指定值的定时任务立刻到点。

---

## 下一步

- 查公开函数和类型：[API 参考](05-api-reference.md)
- 学习后台任务、插件网页等用法：[高级主题](07-advanced.md)
- 查找所有插件：[插件使用手册](09-plugins.md)
