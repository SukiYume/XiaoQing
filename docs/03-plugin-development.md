# 03 - 插件开发指南

中文 | [English](en/03-plugin-development.md)

跟着这篇教程，你会先写出一个能在 QQ 里用的问候命令 `greet_demo`，再给同一个插件加上会话、定时任务和持久数据，最后学会调用别的插件。只想查函数签名时，直接看 [API 签名速查](05-api-reference.md)。

> [!TIP]
> 开始前先按 [快速开始](01-getting-started.md) 把 Bot 跑起来。只写一个简单命令时，读完 [五步创建插件](#五步创建插件) 就够了，后面的章节用到时再看。

---

## 插件信任模型

插件是受信任的 Python 代码。它和 Bot 在同一个进程里运行，操作系统权限也一样：Bot 能读的文件，插件都能读。所以安装插件之前，部署者要确认来源并审查代码。

Core 给每个插件准备自己的配置、secret 和数据目录，按声明签发 capability（插件能调用的 Core 功能），限制每次调用的时间和并发，并负责加载和关闭插件。

> [!WARNING]
> 这些机制用来管理正常的插件，挡不住恶意代码。部署时只装可信插件，给 Bot 最小的系统权限，网络服务只监听回环地址，需要对外访问时走受控的反向代理。

Core 调用插件入口前，都要先过这个插件的执行 gate（控制插件调用的闸门）。gate 决定同时跑几个调用、最多排队多少个、一次最多跑多久。以用户发来的命令为例：

| 情况 | Core 怎么做 | 用户看到什么 |
|---|---|---|
| 同时运行的调用到了上限 | 新调用排队 | 轮到它时照常回复 |
| 等待队列也满了 | 马上拒绝 | `⚠️ 插件繁忙，请稍后重试（request_id：…）` |
| 调用超时，排队时间也算在内 | 取消调用，冷却时间内拒绝新调用（这叫熔断） | 这次是 `⚠️ 插件执行超时，请稍后重试（request_id：…）`，冷却期内是 `⚠️ 插件当前不可用，请稍后重试（request_id：…）` |
| 入口连续抛出异常，次数达到熔断阈值 | 冷却时间内拒绝新调用 | 冷却期内是 `⚠️ 插件当前不可用，请稍后重试（request_id：…）` |
| 插件正在重载或已卸载 | 不接新调用 | `⚠️ 插件正在重载或已卸载，请稍后重试（request_id：…）` |

只有从入口抛出来的异常才计入熔断次数，插件自己接住并回复的错误不算。各项上限和默认值见 [插件执行配置](06-configuration.md#插件执行配置)，重载时怎么换到新版本见 [生命周期](#生命周期)。

---

## 五步创建插件

下面从零创建 `greet_demo`。完成后，发送 `/greet_demo 小青`，Bot 会回复“你好，小青！”。

### 1. 创建目录

在 `plugins/` 下建一个目录，放三个文件：

```text
plugins/greet_demo/
├── __init__.py
├── plugin.json
└── main.py
```

`__init__.py` 留空即可。目录名和 Manifest（也就是 `plugin.json`）里的 `name` 必须一致，而且要是小写 ASCII 的 Python 标识符：只用小写字母、数字和下划线，不以数字开头，也不能是 Python 关键字。

### 2. 编写 Manifest

`plugin.json` 告诉 Core 这个插件叫什么、入口在哪、有哪些命令：

```json
{
  "schema_version": 1,
  "name": "greet_demo",
  "version": "0.1.0",
  "description": "问候示例",
  "entry": "main.py",
  "concurrency": "parallel",
  "commands": [
    {
      "name": "greet_demo",
      "triggers": ["greet_demo", "示例问候"],
      "effect": "read",
      "help": "向指定名字问好",
      "usage": "/greet_demo <名字>",
      "contexts": ["private", "group"],
      "examples": ["/greet_demo 小青"],
      "invalid_examples": ["/greet_demo"]
    }
  ],
  "schedule": [],
  "dependencies": []
}
```

`triggers` 是用户能发的触发词，这里 `/greet_demo` 和 `/示例问候` 都能用。`name` 是传给代码的固定命令名，不管用户发的是哪个触发词都一样。`help` 和 `usage` 会出现在 `/help` 里。`effect: read` 表示这条命令只查询，不改数据。每个字段的含义见 [Manifest 参考](#manifest-参考)。

### 3. 编写入口

把下面的代码写进 `main.py`。用户的命令匹配后，Core 调用 `handle()`，再把它返回的消息发回当前会话：

```python
# plugins/greet_demo/main.py
from __future__ import annotations

from typing import Any

from core.interfaces import PluginContextProtocol
from core.plugin_base import segments


async def handle(
    command: str,
    args: str,
    event: dict[str, Any],
    context: PluginContextProtocol,
) -> list[dict[str, Any]]:
    # 去掉首尾空白；没写名字时返回用法提示
    name = args.strip()
    if command == "greet_demo" and name:
        return segments(f"你好，{name}！")
    return segments("用法：/greet_demo <名字>")
```

用户发送 `/greet_demo 小青` 时，`command` 是 `greet_demo`，`args` 是 `小青`。`segments()` 把文字包成 QQ 能发的消息段。没写名字时，回复用法。

代码多了可以拆成几个文件。插件内部用相对导入，比如从同目录的 `formatters.py` 导入：

```python
from .formatters import format_greeting
```

### 4. 加载插件

Bot 还没启动时，直接启动：

```bash
python main.py
```

Bot 已经在运行时，由 Bot 管理员发送 `/reload`。Core 先重载已加载的插件，再扫描插件目录，加载新插件。

> [!NOTE]
> `/reload` 会直接清掉各插件正在进行的会话，不调用 [`close_session()`](#close_session)。

想在改完文件后自动重载，就打开 `enable_plugin_watcher`。它默认关闭；打开后，Core 每隔 `plugin_poll_interval` 秒检查一次，默认 3600 秒。有些 Python 解释器不支持热重载。这时启动日志里会有一条 `plugin.hot_reload.unavailable` 警告，watcher 不运行，`/reload` 也不重载插件，改完插件要重启 Bot。

### 5. 验证插件

在 QQ 里依次发送：

```text
/plugins
/help greet_demo
/greet_demo 小青
```

第一条的列表里应该有 `greet_demo`，第二条显示用法，最后一条应回复 `你好，小青！`。两个触发词都由新插件注册，所以换成 `/示例问候 小青`，回复也一样。

列表里没有它时，看 `logs/xiaoqing.log`：`plugin.manifest.` 开头的记录说明 `plugin.json` 有问题或缺少依赖，`plugin.load.failed` 说明加载代码时出错。

提交前运行：

```bash
python -m compileall -q plugins/greet_demo
python -m pytest -q
python -m ruff check plugins/greet_demo
python scripts/format_code.py --check plugins/greet_demo
git diff --check
```

它们依次检查语法、测试、代码规范、排版和多余的空白。全仓检查和写法要求见 [代码与验证约定](#代码与验证约定)。

---

## 代码与验证约定

项目支持 Python 3.11 及以上版本。Python 代码把相邻的赋值对齐，表达式在 100 列内尽量写紧凑，用中文注释说清业务边界。公共 API、数据格式和异常的含义由实现和回归测试共同约束，改其中一边时要核对另一边。

### 排版

不用手动对齐，写完后交给脚本：

```bash
python scripts/format_code.py
```

不带路径时，它处理全部受版本控制的代码文件，也包括还没加进 Git 的新文件。加上 `--check` 就只检查、不改文件。也可以在后面写文件或目录，只处理这一部分：

```bash
python scripts/format_code.py --check
python scripts/format_code.py plugins/greet_demo
```

脚本只处理 `.py`、`.js` 和 `.ps1`。HTML、CSS、Shell、VBS 等其他文件保持原样。

| 文件 | 做什么 | 怎么保证含义不变 |
|---|---|---|
| `.py` | 先用 Ruff 整理表达式的换行，再对齐同缩进、相邻行的赋值和多行关键字参数，以及相邻字典项和带类型标注的字段的冒号 | 比对处理前后的 AST |
| `.js` | 用 Pygments 找出 `const`、`let`、`var` 声明，对齐相邻行的赋值 | 比对除空白以外的 token |
| `.ps1` | 用 Pygments 找出 `$变量 =` 声明，对齐相邻行的赋值 | 比对除空白以外的 token |

脚本按语法识别代码，不改字符串和注释的内容。整理后的 Python 像这样：

```python
owner_id    = event.user_id
timeout     = settings.timeout
retry_limit = settings.retry_limit
```

这些写法还得你自己把握：

- 用空行分开独立的逻辑块。脚本只对齐相邻行，不会跨过空行。
- 条件、调用和容器在行宽内看得清时写紧凑，复杂的表达式分成几行。
- JavaScript、HTML 和 PowerShell 保留各自的语法和现有缩进。只对齐相邻而且含义相关的声明。

### 去重与注释

两段代码看着像时，先比三件事：状态归谁管、出错后怎么处理、生命周期多长。三样都相同，才抽成公共工具。协议、资源所有者或事务边界不同时，要保留各自的边界，让人看得出区别。

删除走不到的分支、失效的兼容代码和没用的导入前，先在这四处找还有没有用到它：

- 调用者
- `plugin.json` 里的入口
- 动态加载
- 测试引用

注释用中文写，说清这些光看代码看不出来的事：

- 时间和金额的单位
- 取消时资源归谁释放
- 原子提交的顺序
- 缓存什么时候失效
- 权限边界
- 兼容约定

函数名已经说清楚的简单动作，可以不写注释。测试的注释写明触发条件、预期的结果，以及怎么和其他测试隔离。

### 验证与文档

先跑受影响模块的测试，再跑全仓检查：

```bash
python scripts/format_code.py --check
python -m ruff check .
python -m mypy core plugins
python -m pytest -q -n auto --cov=core --cov=plugins --cov-report=term-missing
git diff --check
```

`greet_demo` 的测试可以从这一条开始，写在 `tests/plugins/greet_demo/test_greet_demo.py`：

```python
# tests/plugins/greet_demo/test_greet_demo.py
import pytest

from plugins.greet_demo.main import handle


@pytest.mark.asyncio
async def test_greets_by_name():
    # 直接调用公开入口，验证返回的消息段结构
    reply = await handle("greet_demo", "小青", {}, None)

    assert reply == [{"type": "text", "data": {"text": "你好，小青！"}}]
```

它从公开入口 `handle()` 进去，只看返回了什么。以后改动函数内部，只要回复没变，测试就不用改。这里的 `handle()` 没用到 `context`，所以传 `None` 就行；入口用到 Context 时，传一个带有相应功能的测试 Context。

#### 测试放在哪里

测试按当前功能组织：

| 位置 | 测什么 |
|---|---|
| `tests/core` | Core 的行为 |
| `tests/transport` | 协议与传输 |
| `tests/plugins/<plugin>` | 插件 |
| `tests/integration` | 几个组件怎么协作 |
| `tests/tooling` | 测试辅助工具与打包资源 |

#### 测试写什么

- 覆盖当前功能约定的行为：输入、输出、状态变化、错误处理、权限、并发和资源的生命周期。
- 修复业务问题时，在对应功能的测试里补充或调整用例，不单独保留针对某次修复的测试。
- 从公开入口进去：命令、服务、定时任务和模块的公开函数。
- 执行流程相同的用例用参数化合并。
- 测试数据放在临时目录或临时数据库里。
- Web 客户端的测试执行实际的 JavaScript。
- 样例 URL 用来验证解析、配置传递和访问策略。
- 多个测试文件共用的替身和辅助放在 `tests/helpers/`，测试文件之间不互相导入。

#### 替身放在哪里

替身是测试里用来代替真实依赖的对象，只放在这些边界上：

- 网络和外部服务
- 模型网关
- 消息发送
- 时钟
- 随机数
- 子进程
- 进程全局的日志配置
- 操作系统
- 第三方库

Core 和插件自己的函数、常量和模块状态不替换，只有这几种例外：

- **停住并发**：要把并发停在某个确切位置时，在那一处包一层屏障，放行后照常调用原函数。
- **注入失败**：要在真实输入走不到的确切位置验证失败处理时，在那一处注入失败。
- **重置状态**：模块级的锁、缓存和后台任务句柄在测试之间重置。
- **换掉路径**：指向固定文件位置的常量换成临时目录。
- **缩短等待**：超时、轮询间隔这类等待时长调短，测试不真的等。
- **调低上限**：上限要喂很大的数据才碰得到时，调低那个上限。
- **模拟缺依赖**：可选依赖是否可用的标志换成“不可用”，验证缺依赖时的行为。

#### 断言看什么

断言看运行结果和有效的数据约定。下面这些交给代码审查，不写进测试：

- 提示词、人设、帮助文字和常量的原话
- 文档措辞和注释
- 固定的供应商域名
- 已删除文件的清单
- 源码怎么实现

#### 重复代码检查

`core`、`plugins`、`scripts` 和 `main.py` 里，不能有两个函数体一模一样的函数。这项检查随测试一起跑，也可以单独运行：

```bash
python -m pytest tests/tooling/test_check_redundancy.py
```

函数体不到 8 行的小函数不算，只有 `...`、`pass` 或 `raise NotImplementedError` 的接口声明也不算。查出重复时，留一份，其余改成调用它。确实要各留一份的，在这个测试文件的 `ALLOWED` 里写明原因。

#### 文档写在哪里

| 文档 | 写什么 |
|---|---|
| README | 当前的用法和配置 |
| ARCHITECTURE | 每个模块负责什么、数据怎么流动、状态和资源归谁管 |
| 项目手册 | 公开约定 |

命令、权限和别名要和 `plugin.json` 一致。多个模块共用的约定只详细写一处，其他地方链接过去。

---

## 插件目录与发行资源

`greet_demo` 有三个文件就够了。命令多了，或者要带上模板时，常见的目录是这样：

```text
plugins/example/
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

插件每加载一次，就产生一个“加载代”，也就是这次载入的代码和状态。Core 在加载时给这些文件做快照，用来判断它们有没有变：

- 全部 Python 源码
- 插件根目录的 JSON
- `watch_files` 声明的嵌套文件

每一代都只从自己快照里的 Python 源码导入代码。也就是说，加载后改动磁盘上的 `.py`，要等重载才生效。其他 JSON 只记录有没有变，Core 不保留它们的内容；插件去读，读到的就是磁盘上的当前内容。

上面的 `resources/template.json` 不在插件根目录。想让 watcher 也盯着它，就写进 `watch_files`。这里最多写 64 项，只能写小写的 `.json` 路径，不能放在插件的 `data/` 或任何 `__pycache__/` 下：

```json
{
  "watch_files": ["resources/template.json"]
}
```

运行时产生的数据写到 `context.data_dir`，不写进插件目录。要随项目发行的资源，在 `pyproject.toml` 的 setuptools `package-data` 里声明，才会打包进 wheel 和 sdist。资源契约测试会检查它们有没有打包进去。

`entry` 写成从插件目录开始、用 `/` 分隔的规范 `.py` 路径，比如 `main.py` 或 `handlers/main.py`。不能用绝对路径、反斜杠、`.` 或 `..`，也不能用 `__init__.py`，或放在插件的 `data/`、任何 `__pycache__/` 目录下。源码和资源必须真的在插件目录里，不能用链接指到外面。

---

## Manifest 参考

你可以在 `greet_demo` 的 `plugin.json` 上慢慢加功能，用到哪个字段再查哪个。Core 不接受下面没列出的字段，字段名拼错时插件不会加载。

### 顶层字段

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `schema_version` | `1` | `1` | Manifest 格式的版本，目前只能是 `1` |
| `name` | string | 必填 | 插件名，和目录名一致 |
| `version` | string | `0.0.0` | 插件版本 |
| `description` | string | 空 | 给用户看的功能摘要 |
| `author` | string | 空 | 作者信息 |
| `entry` | string | `main.py` | Python 入口，从插件目录写起的路径 |
| `enabled` | boolean | `true` | 要不要加载这个插件 |
| `concurrency` | `parallel` / `sequential` | `parallel` | `parallel` 允许几个入口同时运行，`sequential` 一次只运行一个 |
| `commands` | array | `[]` | 命令，可以一层层带子命令 |
| `schedule` | array | `[]` | 按 cron 运行的定时任务 |
| `dependencies` | array | `[]` | 插件要导入的 Python 模块 |
| `watch_files` | array | `[]` | 快照里另外要加的文件 |
| `services` | array | `[]` | 提供给别人调用的服务 |
| `uses_services` | array | `[]` | 要调用的服务 |
| `capabilities` | array | `[]` | 向 Core 申请的 capability |
| `forget` | string / `null` | `null` | 忘掉一个范围时 Core 调用的入口函数名，见 [`forget()`](#forget) |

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
| `name` | string | 必填 | Python 模块名，Core 要能不导入它就找到它，不能以 `plugins` 开头 |
| `required` | boolean | `true` | 缺了它还加载不加载插件：`true` 不加载；`false` 照常加载，适合缺了也能显示帮助、或者只少一部分功能的模块 |
| `description` | string / `null` | `null` | 这个依赖用来做什么 |

Core 会在导入插件前检查这些模块在不在，但不负责安装。依赖要通过 `requirements.txt`、项目 extra 或部署环境自己的包管理来装。插件正在运行时，如果重载前发现缺了必需的模块，Core 就不重载，让旧版本继续运行。

`dependencies` 只管 Python 模块。要用其他插件的功能，就写 `services` 和 `uses_services`。加载时，Core 核对服务的所有者、调用方和回调函数；服务此刻能不能用，到调用时再查。

### 命令字段

`greet_demo` 的命令是一条顶层命令，能用这些字段：

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `name` | string | 必填 | 固定的命令名，也是命令 code 的一部分 |
| `triggers` | string[] | 必填 | 顶层触发词，至少一个，不能重复，区分大小写 |
| `help` | string | 必填 | 功能摘要 |
| `usage` | string | `/<首个 trigger>` | 完整用法 |
| `admin_only` | boolean | `false` | 顶层命令只给 Bot 管理员用的简写，写 `true` 就等于 `permission` 写 `bot_admin` |
| `permission` | `public` / `bot_admin` / `group_admin` | `public` | 谁能用 |
| `contexts` | `private` / `group` 数组 | 两者 | 能在哪里用 |
| `priority` | integer | `0` | 顶层命令的匹配优先级，数值大的先匹配 |
| `examples` | string[] | `[]` | 正确样例，最多 16 条 |
| `invalid_examples` | string[] | `[]` | 参数、场景或权限不对的样例，最多 16 条 |
| `effect` | `read` / `write` / `send` / `delete` / `execute` | 不声明 | 命令做的是什么：只查询、改动数据、以小青的身份往外发、删掉找不回来的数据，还是运行参数里的代码，见下文 |
| `subcommands` | array | `[]` | 子命令 |

一条命令有几种操作时，就把它们拆成子命令，子命令下面还能再分。子命令用这些字段：

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `name` | string | 必填 | 规范名，同一级里不能重复，匹配时不分大小写 |
| `aliases` | string[] | `[]` | 别名，同一级里不能重复，匹配时不分大小写 |
| `help` | string | 必填 | 功能摘要 |
| `usage` | string | 必填 | 完整用法 |
| `match` | `prefix` / `exact` | `prefix` | `prefix` 后面可以跟业务参数。`exact` 后面不能再有别的文字，有的话就停在父命令 |
| `permission` | 权限枚举 | 继承父节点 | 可以比父命令更严 |
| `contexts` | 场景数组 | 继承父节点 | 可以比父命令更少 |
| `examples` | string[] | `[]` | 正确样例，最多 16 条 |
| `invalid_examples` | string[] | `[]` | 错误样例，最多 16 条 |
| `effect` | `read` / `write` / `send` / `delete` / `execute` | 叶子继承父节点；带子命令的节点不继承 | 见下文 |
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

几条命令都能匹配时，Router 先比 `priority`，再比触发词长度。两个插件的触发词和 `priority` 都一样时，Core 报 `CommandConflictError`，后来的插件加载失败，已经占用这个触发词的插件照常工作。

> [!WARNING]
> 给正在运行的插件加触发词时要留意：改完 `plugin.json` 再重载，如果撞上别的插件，这个插件的旧版本也不会恢复。要改好后重启 Bot，原因见 [生命周期](#生命周期)。

#### 命令性质

`effect` 说明命令做的是什么。agent 这类调用方只看这项声明，不需要为某个插件写专门的代码。它有五个值：

| 值 | 用在什么时候 |
|---|---|
| `read` | 只查询或计算，只在当前会话回话 |
| `write` | 新增或修改数据和状态，包括用户的记录、设置、外部设备或服务的状态和后台作业。标完成、标取消（记录还在）、编辑和开关都算 |
| `delete` | 删掉本人用普通命令找不回来的数据、记录或凭证，比如删一条记录、清空一个列表、退出登录或吊销保存的凭证、覆盖密钥、忘掉、重置 |
| `send` | 以小青的身份往当前会话以外发，比如别的会话、别的人或外部服务 |
| `execute` | 运行参数里给的代码或命令，做什么由参数决定，比如 Python、Shell、服务器命令，以及交给编程助手、智能设备或另一个 agent 去办的一段要求 |

声明时看处理器实际做了什么，不按命令名猜。一条命令按参数不同，既能写也能删时，写 `delete`。比如 `set <值>` 和 `set clear` 是同一个节点，就写 `delete`。发行的插件每条命令都有声明。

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
- 定时任务到点时没有人在场，agent 按下表处理：

| 命令 | 没有人在场时 |
|---|---|
| `read` | 直接执行 |
| `write` | 记成待批准项，等发起人在私聊里点头。他对这串定时任务说过不用再问的命令码除外 |
| `execute` | 记成待批准项，同样等他点头。只有一字不差的那条命令文本才能免问 |
| `delete`、`send` 和一路都没声明的命令 | 一律等他点头，不能免问 |

更多规则见 [xiaoqing_agent](../plugins/xiaoqing_agent/README.md#定时任务)。

### 调度字段

想让 `greet_demo` 每天早上 8 点主动问好，就在 `schedule` 数组里加一项：

```json
{
  "handler": "scheduled_daily",
  "id": "greet_demo.daily",
  "cron": {"hour": 8, "minute": 0},
  "delivery": "broadcast",
  "group_ids": [123456789],
  "description": "每日问候",
  "enabled": true
}
```

时间按 Bot 配置的时区算。到点后，Core 调用 `main.py` 里的 `scheduled_daily()`，写法见 [调度函数](#调度函数)。`123456789` 是占位群号：`plugin.json` 随仓库发布，不要写真实群号。真实群号要写进部署配置，后面会讲。

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `handler` | string | 必填 | 入口模块里的公开异步函数名 |
| `cron` | object | 必填 | APScheduler `CronTrigger` 的参数 |
| `id` | string / `null` | `null` | 任务 ID，插件内不能重复。没写时用 `handler` |
| `delivery` | `broadcast` / `targeted` / `reply` / `silent` | `broadcast` | Core 怎么发送结果 |
| `group_ids` | positive integer[] / `null` | `null` | 发到哪些群，不能重复。没写时用 `default_group_ids` |
| `description` | string / `null` | `null` | 任务说明 |
| `enabled` | boolean | `true` | 启用还是停用这个任务 |

加载插件时，Core 会检查投递模式和 `group_ids`，Scheduler 再检查处理函数、cron 和任务 ID。

> [!WARNING]
> 处理函数、cron 或任务 ID 有错时，后果要看什么时候发现。启动时发现，整个 Bot 会启动失败。运行中加载或重载插件时发现，日志里会有一条 `plugin.change_handler.failed` 警告，这个插件的定时任务都不运行，命令照常可用。

`delivery` 决定任务到点后怎么处理：

| 模式 | 适合什么 | Core 怎么做 |
|---|---|---|
| `broadcast` | 每个群都发同样的内容 | 把处理函数返回的消息段发给这个任务的全部目标群 |
| `targeted` | 每个群内容不同，或者要私聊发给某个人 | 接收处理函数返回的 `ScheduledDelivery`。群目标必须在这个任务的目标群里；也可以发私聊，但 QQ 号必须是正整数 |
| `reply` | 有人请求，过一阵才有结果 | 接收处理函数返回的 `ScheduledDelivery`，发回插件记下的请求所在会话，群目标不受群列表限制。这个 Context 不能主动发送 |
| `silent` | 只做维护 | 只执行处理函数，没有发送目标，忽略返回值。这个 Context 不能主动发送 |

`broadcast` 和 `targeted` 按这个顺序找目标群，哪一处先写了就用哪一处：

1. 部署配置里的 `config.plugins.<插件名>.schedules.<任务 ID>.group_ids`
2. 任务里的 `group_ids`
3. 全局 `default_group_ids`

任务 ID 就是任务的 `id`，没写 `id` 时是 `handler`。比如要在自己的部署里给 `greet_demo.daily` 指定群，就把这段合并进 `config.json`，再把占位群号换成真的：

```json
{
  "plugins": {
    "greet_demo": {
      "schedules": {
        "greet_demo.daily": {"group_ids": [123456789]}
      }
    }
  }
}
```

部署配置里写空列表，这个任务就不发往任何群。消息按 `group_ids` 列表里的顺序发。每次执行都会重新读取目标群，所以改完配置后发送 `/reload` 就会生效。

`silent` 和 `reply` 没有目标群，不能写 `group_ids`。插件重载后，会换掉它自己的全部定时任务。

---

## 运行入口

入口是 Core 按名字在 `main.py` 里找的函数。前面的 `greet_demo` 只写了 `handle()`，下面这些按需要添加。没有 `handle()` 时，`plugin.json` 里的命令不会注册，日志里会有一条 `plugin.load.missing_handle` 警告。

### `handle()`

用户的命令匹配到这个插件时，Core 调用：

```python
async def handle(command, args, event, context): ...
```

- `command`：Manifest 里顶层命令的固定名称。
- `args`：顶层触发词后面的文字。
- `event`：原始 OneBot 事件。
- `context`：这次调用用的 Context，带有当前插件、用户、群和 request ID 的信息。

命令有子命令时，先看 Core 匹配到了哪一条，以及后面还剩什么参数：

```python
# 从 context 取出 Core 已校验权限的命令节点与剩余参数
invocation = context.command_invocation
node_name  = invocation.node.name
arguments  = invocation.arguments
```

以前面的待办命令为例，用户发送 `/todo add 写周报` 时，`node_name` 是 `add`，`arguments` 是 `写周报`。

只按第一级子命令分发时，用这个函数更省事：

```python
# plugins/example/main.py
from core.router import resolve_context_subcommand

# 按 Core 解析结果分发一级子命令，避免绕过权限检查
action, arguments = resolve_context_subcommand(context, "example.todo", args)
if action == "add":
    return segments(f"记下了：{arguments}")
return segments("用法：/todo <subcommand>")
```

第二个参数写 `<插件名>.<命令名>`。函数返回 Core 解析到的子命令规范名，以及后面的参数。用户写的是别名 `新增` 时，也会得到 `add`；如果停在根命令，子命令名就是空串。

> [!WARNING]
> 选子命令时，以 Core 的解析结果为准。Core 只按空白逐级匹配，再检查匹配到的那个节点的权限和场景。如果你用 `parse()` 处理引号、`--` 或选项，再自己选子命令，就可能进入 Core 没检查过权限的子命令。`parse()` 只用来处理子命令后面的业务参数。

#### 参数解析

`greet_demo` 只收一个名字，用 `args.strip()` 就够了。参数里有引号、选项，或者整数有范围时，用 Core 的解析器：

```python
from core.args import parse, parse_int, tokenize

# 解析位置参数、选项和带范围校验的整数
parsed  = parse(args)
target  = parsed.first
limit   = parse_int(parsed.opt("limit"), minimum=1, maximum=100)
verbose = parsed.has("v")
words   = tokenize(args, strict=True)  # 引号未闭合时抛出 ValueError
```

用户输入 `"小 青" --limit 5 -v` 时，`target` 是 `小 青`，`limit` 是 `5`，`verbose` 是 `True`。

- `parse()` 支持单字母短选项、ASCII 长选项和 `--key=value`。`--` 后面的内容都当作位置参数。
- `tokenize()` 把文字切成一个个词。引号没有闭合时，默认按空白切分。命令要求引号必须闭合时，传 `strict=True`，这时没闭合会抛出 `ValueError`。
- `parse_int()` 只认 ASCII 十进制整数，并检查范围。写错或超出范围时返回 `None`，否则返回 `int`。

完整的返回结构见 [API 参考的参数解析](05-api-reference.md#参数解析)。

### `handle_session()`

有些命令要问完一句再等用户回答。`handle()` 里可以开一个 Session（会话）。之后，同一个人在同一处发的消息，Core 会先交给这个入口。只有 URL 或只叫 Bot 名字的消息除外，它们走自己的入口，见 [入口选择顺序](#入口选择顺序)：

```python
async def handle_session(text, event, context, session): ...
```

`text` 是用户这次发的话，`session` 是可以改的工作副本，用 `session.get()` 读，用 `session.set()` 改。函数正常返回后，Core 一次保存全部修改。如果抛出异常，这次修改不保存，Core 会调用 [`close_session()`](#close_session)，再结束会话。

> [!WARNING]
> 在 `handle_session()` 里不要再调用 `context.update_session()`。Core 已经为它开了会话事务，再开一层会抛出 `RuntimeError`，会话也会因此结束。`context.update_session()` 用在 `handle()` 和后台任务里，例子见 [会话](#会话)。

返回值也会影响 Core 怎么处理后面的步骤：

- 返回消息段列表：Core 把它发给用户。没有话要回时返回空列表 `[]`，Core 就不再往下找命令。
- 返回 `None`：这句话继续走命令匹配。
- 返回字符串：Core 记一条 `session.invalid_result` 警告，丢掉字符串，再继续走命令匹配。所以要写成 `segments("文字")`。

这三种情况都会保存对 `session` 的修改。

### `close_session()`

会话占着连接、后台任务等资源时，在这里回收。没写这个函数，会话就直接结束：

```python
async def close_session(event, context, session): ...
```

Core 只在这些情况下调用它：

- 用户发送退出词。
- 此人不能再使用这个插件的任何顶层命令。
- `handle_session()` 抛出异常。
- 命令执行器丢掉命令新开的一次性会话。

这里抛出的异常只会记进日志，会话照常结束。

> [!NOTE]
> 会话超时、插件自己调用 `end_session()` 和 `/reload` 清空会话时，都不会调用它。这些情况也要释放的资源，不能只靠 `close_session()` 回收。
>
> `handle_session()` 超时，或者被 gate 拦下时，也不调用它：这次的修改不保存，会话还在。

### `handle_smalltalk()`

插件被配成 `smalltalk_provider`（处理闲聊的插件）时，Core 把普通聊天交给它：

```python
async def handle_smalltalk(text, event, context): ...
```

### `observe_message()`

`smalltalk_provider` 想了解聊天的上下文时，可以加上这个入口：

```python
async def observe_message(clean_text, event, context): ...
```

Core 判断完这条消息要不要处理后，会先调用它，再处理 URL。所以群里没叫 Bot 的普通消息，它也能看到。Core 忽略它的返回值。

URL、命令、带命令前缀的文本和活动会话里的输入都不会交给它。

### `handle_url()`

用户只发来一个链接时，由名为 `url_parser` 的插件处理：

```python
async def handle_url(url, event, context): ...
```

### `call_bot_name_only()`

当前的 `smalltalk_provider` 可以单独处理只叫名字的消息：

```python
# plugins/greet_demo/main.py
async def call_bot_name_only(context):
    # 用户仅呼喊 Bot 名字时返回一句简短应答
    return segments("我在")
```

正文只有 Bot 名字，或者只 `@` 了机器人、没带图，都算只叫名字。对方多半只是想知道机器人在不在，所以要快点回答：Core 直接调用这个入口，不走 `handle_smalltalk()`。

`xiaoqing_chat` 从 `bot_name_only_replies` 里随机挑一句，发出后记进聊天记录。这个人接下来一分钟内的那句话，会算作在跟她说。如果对方后面的消息已经在排队，她就不回答这一声，直接处理后面的内容。

### 入口选择顺序

Dispatcher 先清洗消息，再判断这条群消息该不该处理，然后从上往下找入口：

1. 内容只有 URL 时，调用 `handle_url()`。
2. 只叫了 Bot 的名字时，调用 `call_bot_name_only()`。
3. 有活动会话时，调用所属插件的 `handle_session()`。返回 `None` 时，继续匹配命令。
4. 匹配到命令时，调用 `handle()`。
5. 剩下的普通文字交给当前 `smalltalk_provider` 的 `handle_smalltalk()`。

群静音时，跳过 `handle_url()` 和 `handle_smalltalk()`，其他入口照常。

如果消息以命令前缀开头，后面第一个字符是字母，却没有匹配的命令，Core 会统一回复 `❓ 未知命令: /…`，并提示用户查看 `/help`。

### 生命周期

插件要在加载时打开数据库、启动后台任务或 Web 服务时，写这两个函数：

```python
async def init(context): ...


async def shutdown(context): ...
```

`init()` 负责创建插件的全部资源。`shutdown()` 按相反的顺序关闭任务、连接、数据库和 Web 服务：后创建的先关。两个函数各自限时 30 秒，也受执行 gate 的时限约束。只有 `init()` 成功，Core 才会开放这一代的入口。

热重载时，Core 这样换代：

1. 检查新的 `plugin.json` 并给文件做快照。如果 `plugin.json` 写错、文件不见了，或 `enabled` 改成了 `false`，就停用旧版本，重载到此结束。如果只是缺少必需依赖，或读 `plugin.json` 失败，就让旧版本继续运行。
2. 旧版本不再接新调用。Core 取消正在运行的调用，等它们收尾。默认最多等 5 秒，可用 `drain_timeout_seconds` 修改。
3. 调用旧版本的 `shutdown()`。
4. 导入新版本并运行它的 `init()`。成功后，新调用才会交给新版本。

所以，正在运行的协程要让取消信号传下去，还要在 5 秒内释放自己占着的资源。比如用 `async with`，或在 `finally` 里清理。

> [!WARNING]
> 新版本可能换不上：
>
> - **能恢复旧版本**：`plugin.json` 没改，入口文件有语法错误，或新版本的 `init()` 失败。Core 先清掉新版本，再恢复旧版本并重新运行它的 `init()`。新版本是在 `init()` 里失败的，Core 会先调用它的 `shutdown()`，所以 `init()` 只做到一半时，`shutdown()` 也要能正常收尾。
> - **要重启 Bot**：改过 `plugin.json` 后新版本没换上，模块代码导入到一半时抛出异常，或新旧版本没有按时收尾、`shutdown()` 失败。Core 停用这个插件，并记录 `plugin.quarantined`。在这之后，`/reload` 不再重载任何插件，修好后要重启 Bot。

### 调度函数

前面的 `greet_demo.daily` 用的是 `broadcast`，所以在 `main.py` 里加上同名的处理函数：

```python
# plugins/greet_demo/main.py
async def scheduled_daily(context):
    # broadcast 模式下，返回值会发往该任务的全部目标群
    return segments("早上好")
```

这里没有用户在发消息，调度 Context 的身份是系统。它也带着这个任务声明的目标群。函数返回消息段后，Scheduler 把它发到全部目标群。

每个群要发不同的内容时，把 `delivery` 改成 `targeted`，为每个群返回一条 `ScheduledDelivery`：

```python
# plugins/greet_demo/main.py
from core.delivery import ScheduledDelivery


async def scheduled_group_status(context):
    # targeted 模式下，逐群返回各自的目标与消息内容
    return [
        ScheduledDelivery.group(group_id, segments(f"群 {group_id} 状态正常"))
        for group_id in context.default_groups()
    ]
```

要发私聊时，用 `ScheduledDelivery.private(user_id, message)`。

有人请求一件要等一会儿才有结果的事时，用 `reply`。分两步做：

1. 处理请求时，把这条消息所在的会话记进插件数据：群聊记群号，私聊记 QQ 号。
2. 结果出来后，在定时任务里返回发往那里的 `ScheduledDelivery`。

结果会回到请求所在的群或私聊，部署配置里不用列出这些群。

> [!WARNING]
> Core 不会核对目标会话里是不是真的有人请求过。插件只能发回从请求事件里记下的会话。

#### 发送前确认，发送后结算

返回 `ScheduledDelivery` 后，消息还要排队，等前面的消息发完并收到回执。在这期间，对方可能关掉功能或重置会话，插件也可能热重载。你可以写两个函数：一个在发送前再检查一次，另一个在发送后保存插件自己的状态。把它们的名字交给 `ScheduledDelivery`，再用 `payload` 带上普通数据。写了 `settle` 时，这些数据要能写成 JSON：

```python
from core.delivery import ScheduledDelivery
from core.interfaces import DeliveryTarget

delivery = ScheduledDelivery(
    DeliveryTarget("private", user_id),
    tuple(segments(text)),
    confirm = "confirm_delivery",  # async def confirm_delivery(payload, context) -> bool | dict
    settle  = "settle_delivery",  # async def settle_delivery(payload, delivered, message_ids, ticket, context)
    payload = {"chat_id": f"u{user_id}", "text": text},
)
```

这两个函数也放在入口模块里。Core 会把还没结算的记录存在 `<data_root>/scheduled_receipts/`。每条消息按这个顺序处理：

1. 写了 `settle` 时，Core 先登记这条消息。
2. Core 调用 `confirm`。它返回 `True` 或一个字典就发送，这个字典叫票据。返回其他值或抛出异常时，这条不发，按没送达结算。
3. Core 先存下票据，再把消息交给传输层。票据和 `payload` 一样，写了 `settle` 时也要能写成 JSON。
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

和 `forget` 一样，Core 每次都按名字从插件当前加载的那一代里找到这两个函数。Context 的身份和这次定时任务相同。所以，插件在返回消息后热重载，确认和结算就由新版本做，不会改到旧版本内存里的缓存。两个函数都需要的认领编号、标识等，确认时占下、结算时要放开，就要放进票据，让新版本也知道该放开哪些。

- 确认时插件没加载：消息不发。
- 结算时插件没加载：Core 留着已保存的结果，等正在进行的重载完成后再处理。如果插件被停用或卸载，就等它再次加载。Bot 重启后也会接着处理。
- `settle` 抛出异常：插件在运行时，Core 60 秒后重试；插件没在运行时，等它再次加载后重试。同一结果可能交给 `settle` 多次，所以要按 `payload` 里的编号去重。
- 进程中途停止：消息已经交给传输层、还没收到最终回执的，恢复后按“不知道结果”结算；还没交给传输层的，按没送达结算。
- 忘掉这个会话：Core 删掉还没结算的记录，不再调用 `settle`。这时正在确认的消息也不再发送。

`settle` 不能和 `receipt` 一起用。`receipt` 是写成闭包的发送回执，用法见 [消息返回](#消息返回)。

#### 只做维护

只需要清理数据、刷新缓存或回收资源时，用 `silent`，做完后返回 `None`。

### `forget()`

插件按人（`u<QQ号>`）或按群（`g<群号>`）保存数据时，要能在用户重置后清掉它。先在 `plugin.json` 里写 `"forget": "forget"`，再在入口模块里写：

```python
async def forget(scope: str, context) -> None:
    ...  # 删掉这个范围的数据；清不掉时抛出异常
```

例如，`greet_demo` 想记住每个人上次用的名字，可以给每个范围存一个文件。下面的 `forget()` 会把它连同备份一起删掉：

```python
# plugins/greet_demo/main.py
from core.atomic_store import AtomicJsonStore
from core.plugin_base import run_sync


async def forget(scope: str, context) -> None:
    # 同时删掉主文件与 .bak 备份，避免已遗忘的数据从备份恢复
    store = AtomicJsonStore(context.data_dir / "names" / f"{scope}.json")
    await run_sync(store.path.unlink, missing_ok=True)
    await run_sync(store.backup_path.unlink, missing_ok=True)
```

Core 在有人发送 `/xc 重置` 时调用它。`scope` 取决于发送命令的会话：私聊是这个人自己的 `u<QQ号>`，群聊是这个群的 `g<群号>`。

Core 会找出插件目录里每个在 `plugin.json` 声明了 `forget` 的插件，再按它们的状态处理：

| 插件当时的状态 | Core 怎么做 |
|---|---|
| 已加载 | 同时调用这些插件，Context 的身份是生命周期主体，每个插件限时 10 秒 |
| 已加载，但抛出异常、超时或正在关闭 | 把插件和范围记进 `<data_root>/forget_pending.json`，5 分钟后重试，直到清掉为止 |
| 没加载，而且数据目录里有东西 | 不调用，直接记进同一张表；插件加载或重新加载后马上重试 |
| 没加载，而且数据目录不存在或是空的 | 没有存过数据，所以略过，不记录，也不在回复里计算 |

“没加载”包括插件关着、加载失败、缺依赖或正在重载。“数据目录”是数据根下 Core 交给插件的 `context.data_dir`。重试意味着 `forget()` 可能不止调用一次：范围里已经没有数据时，直接返回即可。`plugin.json` 声明了 `forget`，入口模块里却没有对应函数时，插件不会加载；修好并加载后，Core 会清理之前记下的范围。

**只删当前范围的数据：**

- 私聊范围里只放关于这个人的数据，群范围里只放这个群共有的数据。
- 群里关于某个人的数据不随他的私聊范围删除。
- 用户的定时任务在 Core 的日程表里。重置私聊范围时，由 Core 自己删。Core 也会清掉该范围里还没结算的定时投递记录，私聊和群聊都一样。

**也要清掉备份和记录：** 用 `AtomicJsonStore` 存数据时：

- 每个范围有自己的文件：把主文件和 `<文件名>.bak` 一起删掉。
- 多个范围共用一个文件：先去掉这个范围的条目，再用 `write_with_backup()` 写回整个文件。即使文件里没有这个范围，也要写。`write()` 留下的 `.bak` 是上一代，里面可能还有旧数据。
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

`plugin_name`、`plugin_dir` 和 `data_dir` 分别是插件名、插件源码目录和可写的数据目录。后面几项告诉你这次是谁在哪里发起的：`current_user_id` 是用户 QQ 号，`current_group_id` 是群号，私聊时为 `None`。生命周期和定时任务没有当前用户和群，两者都是 `None`。`principal` 是 Core 签发的身份，`request_id` 用来在日志里查这次请求。`init()`、`shutdown()` 和 `forget()` 不属于任何请求，所以它是 `None`。

### 配置与 secret

只读一项时，用这两个方法：

```python
# 按点分路径读取当前插件自己的公开配置与凭据
model   = context.get_config("ai.default_model")
api_key = context.get_secret("provider.api_key")
```

路径从插件自己的命名空间开始。`greet_demo` 读取 `ai.default_model` 时，实际读的是 `config.plugins.greet_demo.ai.default_model`。

一次操作要读好几项，就先取一个快照，这样操作途中热重载配置，读到的值也来自同一份：

```python
# 同一操作需要多个字段时，取一份只读快照以保证 revision 一致
settings = context.get_settings_snapshot()
config   = settings.plugin_config(context.plugin_name)
secrets  = settings.plugin_secrets(context.plugin_name)
revision = settings.revision
```

- `settings.config` 只有可以共享的字段（`bot_name`、`command_prefixes`、`default_group_ids`、`timezone`、`require_bot_name_in_group`）和当前插件的公开命名空间。
- `settings.secrets` 只有当前插件命名空间里的敏感业务配置。
- `plugin_config()` 和 `plugin_secrets()` 直接返回这个插件的业务配置，分别来自上面两个视图。

读取管理员 secret、取得 OneBot 媒体、订阅配置等特权操作，都由 Core capability 负责。

当前时间和默认目标群也从 Context 取：

```python
now = context.now()
group_ids = context.default_groups()
```

`now()` 使用 Bot 配置的时区。`default_groups()` 的结果取决于调用方式：

| 谁在调用 | 返回什么 |
|---|---|
| `broadcast` 或 `targeted` 定时任务 | Core 给这个任务找到的目标群 |
| `reply` 或 `silent` 定时任务 | 空列表 |
| 命令或生命周期 | 全局 `default_group_ids` |

### 日志与指标

插件用标准库 logger 和 `core.log.LogEvent` 写日志。`PluginContext` 不提供日志器：

```python
# plugins/greet_demo/main.py
import logging

from core.log import LogEvent

log = logging.getLogger(__name__)

# 使用 LogEvent 记录结构化字段：正文自动转成长度与指纹，异常只记类型与位置
log.info(LogEvent("reply.done", chat_id=chat_id, elapsed_s=1.23, reply=text))
log.warning(LogEvent("fetch.failed", source="baike", error=exc))
log.info(LogEvent("cache.cleared"))
```

logger 的名字就是模块名，形如 `plugins.<插件名>.<模块>`。想让 `greet_demo` 的所有模块只显示警告和错误，就在 [日志配置](06-configuration.md#日志配置) 的 `levels` 里设置 `plugins.greet_demo`。也可以写完整的模块名，只改这个模块。

第一条日志的消息部分会像这样：

```text
reply.done chat_id=123 elapsed_s=1.23 reply="<17ch #5948c5c6>"
```

`LogEvent(name, **fields)` 创建时就会隐藏敏感内容，再生成日志文字。字段按传入的顺序显示；没有字段时只显示事件名。值里有空格、引号或 `=` 时，日志会给它加上 JSON 引号。对象里只保留处理后的结果，所以 `str()`、`repr()` 和格式化失败时的备用输出都看不到原始值。

事件名用小写 ASCII，按 `<领域>.<动作>[.<结果>]` 写，例如 `reply.done`、`fetch.failed` 或 `proactive.skip`。日志已经显示 logger 名，所以事件名里不用加插件名。

Core 按下表处理字段的值，从上往下，遇到第一条符合的就停：

| 值 | 输出 |
|---|---|
| `None` | 省略该字段 |
| 布尔 | `true` / `false` |
| 数字：整数、浮点数和其他数值类型（`IntEnum`、`Decimal`、`Fraction`、numpy 标量） | 普通数字，例如 `count=3`、`ratio=0.25` |
| `date`、`datetime`、`time` | ISO 文本，例如 `day=2026-11-17` |
| 异常实例或 `core.log.ExceptionSummary` | 展开成类型、位置和状态码等几个字段，见下文 |
| `dict` | 逐项展开，键写成 `parent.child` |
| 列表、元组、集合 | `[N items]` |
| 字节 | 长度和指纹 |
| 凭据键或正文键下的字符串 | 长度和指纹 |
| 其他键下整串符合 `[A-Za-z0-9_.:/@+-]{1,128}` 的字符串 | 原样 |
| 其他字符串（含空格、中文、控制字符或超过 128 个字符）和其他对象（`Path`、自定义对象等） | 长度和指纹；`Path` 的指纹和 `str(path)` 的相同 |

判断凭据键和正文键时，Core 会看整个键名。如果字典展开成多个字段，就看展开后的整个键名。

- **凭据键**：把键名按 `_` 和 `.` 拆开，只要有一部分是 `token`、`secret`、`password`、`passwd`、`cookie`、`auth`、`authorization`、`credential`、`apikey` 或 `key` 就算。
- **正文键**：先把键名按 `.` 拆成几段。只要有一段是正文段，整个键就是正文键，下面展开的每一项都会脱敏。例如 `payload.file_name` 跟着 `payload` 脱敏。

符合下面任一条件的段就是正文段：

1. 整段是 `name`、`nickname`、`sender_name`、`user_name`、`display_name` 或 `card`。
2. 没有以 `_id`、`_code`、`_count`、`_kind`、`_type`、`_status` 或 `_name` 结尾，而且按 `_` 拆开后，有一部分是 `text`、`content`、`message`、`msg`、`history`、`dialogue`、`reply`、`prompt`、`response`、`raw`、`output`、`input`、`thinking`、`reason`、`goal`、`hint`、`description`、`marker`、`term`、`emotion`、`summary`、`evidence`、`path`、`url`、`uri`、`host`、`payload`、`command`、`cmd`、`query`、`title`、`preview`、`body` 或 `detail`。

所以 `reason_code`、`command_name` 和 `message_type` 按普通键处理。

脱敏后的文字会写成 `<17ch #5948c5c6>`，表示原文有 17 个字符；字节会写成 `<10B #5948c5c6>`，表示有 10 字节。这些值和 `[N items]` 都带空格，所以写进日志时会加 JSON 引号，在 `fields` 里则没有。`#` 后面是指纹，用进程随机密钥对原值做 HMAC，再取前 8 位十六进制。同一进程里，相同的值有相同的指纹，可以对照两条日志；重启后密钥会换，不能和之前的日志对照。

记录异常时，字段会分成下面几项。以 `error=exc` 为例：

- `error`：类型名。
- `error.at`：出错位置，写成 `文件:行`。先找回溯里最深的一帧插件代码（`plugins/`）。没有时，再找项目内其他代码里最深的一帧（`core/`、`scripts/`、`main.py`）。还没有时，取最深的一帧真实文件。异常没有回溯时，不写这一项。
- `error.cause`：顺着 `__cause__` 或 `__context__` 找到最里层的异常，写它的类型名。没有异常链，或用 `raise … from None` 隐藏了它时，不写这一项。
- 状态属性：异常里带着才写，包括 `error.status`（HTTP 状态码，也从 `response.status_code` 或 `response.status` 读）、`error.errno`、`error.winerror`、`error.returncode`、`error.lineno`、`error.colno`、`error.sqlite`（SQLite 错误名）和 `error.module`（导入失败的模块名）。

日志不会写异常消息。例如：

```text
fetch.failed source=baike error=AIRequestError error.at=plugins/greet_demo/main.py:31 error.cause=ConnectionResetError error.status=504
```

`core.log.summarize_exception(exc)` 返回相同内容的 `ExceptionSummary`。把它当作字段值时，写出来也是这几项。

选择字段时，按下面的规则写：

- **标识**：QQ 号、群号、`chat_id`、`message_id` 和 `job_id` 等直接传入，日志里能看到原值。
- **标签**：例如 `status=ok`、`route=chat`、`plugin=pendo`，用不含空格的 ASCII 文字，日志里能看到原值。
- **自由文字**：消息正文、回复、提示词、命令、路径、URL、主机名和昵称等都放在正文键下，日志里只留长度和指纹。
- **程序生成的原因**：写成 `reason_code=`。`reason` 是正文键，写它会让原因也脱敏。
- **异常**：写成 `error=exc`，留下类型、位置、最里层异常的类型和状态属性，不写异常消息。
- **凭据**：不把 token、Cookie 或授权头写进日志。确实需要对照时，就放在凭据键下。

request ID 由 Core 管理，插件不要把它写进日志消息或字段。收到消息、插件处理、发送回复和处理失败的日志，在 request ID 列里都会显示同一个 ID：

| 什么时候 | 怎么给 ID |
|---|---|
| 主动 WebSocket 收到事件 | 客户端收到时给一个 |
| 入站 HTTP | 每个请求一个 |
| 入站 WebSocket | 每帧一个 |
| `command_runner` 代为执行命令 | 每条命令一个 |
| 定时任务 | 每次运行一个 |

`asyncio.create_task`、`asyncio.to_thread` 和 `run_sync()` 都会复制当前上下文，所以后台任务会沿用发起请求的 ID。插件的 `init` 和 `shutdown` 没有 request ID。

如果某个请求启动了一个长期运行的循环，它后来会处理很多请求，不能一直用最初那个请求的 ID。例如处理队列的 worker 要先用 `log_scope(None)` 清掉最初的 ID，再给每项任务换上它自己的 ID：

```python
from core.log import log_scope


async def _worker(self) -> None:
    # 脱离发起请求的上下文，为每个后台任务单独绑定它自己的 request_id
    with log_scope(None):
        while job := await self._next_job():
            with log_scope(job.request_id):
                await self._run(job)
```

Core 的入站调度 worker，以及主动 WebSocket 按发送者排队的 drainer，也这样处理：它们自己没有 ID，处理每个事件时都用那个事件的 ID。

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
# tests/plugins/greet_demo/test_logging.py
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

Core 也会自动统计每条命令的调用次数、耗时和错误。只有进入 `handle()` 且正常返回或抛出异常的调用才计入统计；没能完成的调用，例如被取消、执行超时或被 gate 拒绝，不计入。会话、定时任务和其他入口也不自动统计。

### 插件代内状态

`context.state` 是一份内存字典。同一个加载代的所有入口共用它，适合保存缓存和正在运行的任务：

```python
# plugins/greet_demo/main.py
async def init(context):
    # context.state 只存活于当前插件代，重载后会重置为空字典
    context.state["greeted"] = 0
```

重载到新版本或重启后，这份内容会清空。要留下来的数据，写到 `context.data_dir`。

### 权限与静音

谁能在哪里使用命令，由 `plugin.json` 的 `admin_only`、`permission` 和 `contexts` 决定。Core 会先用 `core.router.command_access` 检查，再调用插件，所以插件不要自己判断管理员身份。

如果有的操作只给管理员，例如写入数据，就把它写成单独的子命令。处理时再确认，这次确实是从这个子命令进来的。完整的检查方式和例子见 [权限模型](07-advanced.md#权限模型)。

插件还能让 Bot 在某个群里暂时不闲聊：

```python
context.mute_group(group_id, duration_minutes=30)
context.unmute_group(group_id)
context.is_group_muted(group_id)
context.get_mute_remaining(group_id)
```

四行依次设置静音、取消静音、查看是否静音和查看剩余时间。`get_mute_remaining()` 返回剩余的分钟数。静音时哪些入口照常，见 [入口选择顺序](#入口选择顺序)。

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

`is_bot_admin` 只用来检查具体对象，例如“只有发起人或 Bot 管理员能停掉这个任务”。能不能使用一条命令，仍由 Manifest 声明、Core 判断，见 [权限模型](07-advanced.md#权限模型)。

插件要主动执行 OneBot Action 时，用 `send_action()`：

```python
from core.plugin_base import build_action, segments

# 主动发往指定群：user_id 传 None，目标无效时 build_action 返回 None
action = build_action(segments("早上好"), user_id=None, group_id=group_id)
if action is not None:
    await context.send_action(action)
```

管理插件可以在自己的管理命令里调用 `context.reload_config()` 或 `context.reload_plugins()`，这条命令的权限要由 Manifest 声明。完整的签名和 capability 列表见 [API 参考](05-api-reference.md#plugincontext)。

---

## 会话

`greet_demo` 现在要求用户一次写完 `/greet_demo 小青`。想先问名字，再等用户回复时，就用会话。把 `main.py` 里的 `handle()` 换成下面这段，再加上 `handle_session()`：

```python
# plugins/greet_demo/main.py
from core.plugin_base import segments


async def handle(command, args, event, context):
    name = args.strip()
    if name:
        return segments(f"你好，{name}！")
    # 没给名字时开启 5 分钟多轮会话，等待用户补充
    await context.create_session({"step": "name"}, timeout=300.0)
    return segments("你叫什么名字？")


async def handle_session(text, event, context, session):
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

结束会话，或只检查还有没有会话时，用：

```python
await context.end_session()
active = await context.has_session()
```

`has_session()` 不会重新计算空闲时间。

使用会话时，还要知道这些规则：

- **归谁**：群聊按群号和用户 QQ 号区分，私聊只按用户 QQ 号区分。同一个会话的操作一个接一个处理。一个人在同一处只能有一个会话。创建新会话会直接替换旧会话，即使旧会话属于别的插件，也不调用旧会话的 `close_session()`。
- **超时**：在设定的空闲时间里没有继续，会话就会结束。之后需要时，再调用 `create_session()` 开始新的流程。
- **退出**：用户只发送 `退出`、`取消`、`exit`、`quit` 或 `q` 时，Core 调用 `close_session()` 并结束会话，然后回复 `已退出当前对话`。前后的空格和英文字母大小写不影响判断，这条消息不会交给 `handle_session()`。
- **权限**：每次继续会话前，Core 都按 [权限模型](07-advanced.md#权限模型) 重新检查。这个人还能使用插件的至少一条顶层命令才会继续。权限被收回，或当前场景不再允许时，Core 会关闭会话。
- **数据**：只放内置的 dict、list、tuple、str、bytes、int、float、bool 和 `None`，字典的键必须是字符串。不要放连接、文件等自定义对象，也不能让数据循环引用自己。最多嵌套 64 层、100000 个节点。

---

## 消息返回

回复一段文字，直接用 `segments("文字")`。想发图片或语音时，再从 `core.plugin_base` 导入相应的函数：

```python
from pathlib import Path

from core.plugin_base import image, image_url, record, segments, text

# 组合文字与网络图片
reply = [
    text("结果如下"),
    image_url("https://example.com/result.png"),
]

# 本地媒体传绝对路径，Core 会转为 file:// URI
local_image = image(str(Path("result.png").resolve()))
voice       = record(str(Path("voice.mp3").resolve()))
plain       = segments("完成")
```

`image()` 和 `record()` 用本地文件，`image_url()` 用网络图片。一个消息段只是回复的一部分；要同时发文字和图片，就像上面的 `reply` 一样，把它们放进列表。

> [!NOTE]
> QQ 会按原样显示 Markdown。`**加粗**`、反引号、代码块和 `#` 标题都会变成普通文字，所以回复里不要用它们。要突出重点，用 emoji 或单独写一行。导出的 `.md` 文件和给模型的提示词可以使用 Markdown。

发消息的入口可以返回：

| 返回值 | 什么时候用 |
|---|---|
| OneBot 消息段列表 | 大部分回复都用这个，纯文字写成 `segments("文字")` |
| 带发送回执的消息段 `DeliverySegments` | 发出后还要保存结果，见下文 |
| 字符串 | 普通入口也能发，但 `handle_session()` 会丢掉。命令由 agent 代为执行时，字符串还会拆成单个字符，所以仍应使用 `segments()` |
| `None` | 没有要返回的消息。在 `handle_session()` 里，`None` 还表示继续匹配命令 |

入口的返回值只能放消息，不能放 Action。把 Action 放进列表返回时，Core 会把它当作消息内容，不会执行。要执行 Action，就用 `await context.send_action(action)`。定时任务用 `targeted` 和 `reply` 时返回 `ScheduledDelivery`，用 `silent` 时返回 `None`，见 [调度函数](#调度函数)。

例如，`greet_demo` 要在问候送达后才记为“已问候”。如果先记下来，发送却失败了，用户就收不到问候。这时返回 `DeliverySegments`，并附上发送回执 `DeliveryReceipt`。下面示例里的 `mark_sent`、`mark_delivery_unknown` 和 `release_reservation` 是插件自己的函数：

```python
from core.delivery import DeliveryReceipt, DeliverySegments


def commit() -> None:
    mark_sent(receipt.message_ids)  # 发出后各条消息的 ID；长回复被拆成几条时每条都有


def unknown() -> None:
    # 已交给传输层但没有回执：消息可能已经发出，也可能没有，message_ids 可能为空。
    # 不能当作确认送达，也不能回滚到可以重新领取的状态，否则可能重复投递。
    mark_delivery_unknown()


receipt = DeliveryReceipt(
    expected_actions = 1,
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
| 有一条明确发送失败（前面几条可能已经送达） | `rollback` |
| 不知道有没有发出去 | `unknown` |

`expected_actions` 写插件交给 Core 的消息条数。长消息由 Core 拆开时，会自动加上多出来的条数。

不知道有没有发出去时，要按业务决定怎么做。公告之类的消息可以看作已经发完，最多只发一次（at-most-once），免得重复。必须保证收到的消息，则留下可以查询的“未知”状态。选哪种做法，都要在帮助和 README 里写明。

插件主动发送时，用 `send_with_receipt()`：

```python
from core.delivery import send_with_receipt

await send_with_receipt(context.send_action, action, receipt)
```

如果发送时抛出异常，要由插件判断结果，再决定回执怎么结算。

文字超过 3000 个字符时，Core 会按消息段的先后顺序自动拆分，优先在换行后断开。想自己拆分时，用 `split_message_segments()`。

> [!WARNING]
> Core 发送时只处理消息段，不检查里面的图片、语音和文件。返回本地文件或外部图片前，插件要自己限制类型、大小、路径和网络请求，可以用 [HTTP](#http) 和 [外部文本与图片](#外部文本与图片) 里的工具。

---

## HTTP、AI 与同步库

### HTTP

插件要请求网络时，先看地址是谁决定的：

- 插件里写好的地址，或管理员配置的地址，用共享 Session 和有界请求。
- 聊天内容决定的地址，用 `core.safe_http`。它会检查目标是不是公网地址。

请求固定的上游时，复用 `context.http_session`，并给这次请求加上限制。例如，下面读取上游的 JSON 状态：

```python
import aiohttp

from core.bounded_http import (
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

共享 Session 由应用创建和关闭，插件不要关它。插件要给每个请求设置超时、重定向、响应大小、内容类型和解析结构的限制。

> [!WARNING]
> `aiohttp_request_bounded()` 不检查目标是不是内网地址。聊天内容能决定请求目标时，必须用 `core.safe_http.fetch_public_html()` 或 `fetch_public_bytes()`。

例如，读取用户发来的网页：

```python
from core.safe_http import fetch_public_html

# 聊天里传入的不可信链接先过 safe_http，拦截内网地址与非法重定向
response = await fetch_public_html(url, timeout_seconds=10)
if response is None:
    return segments("这个链接没有返回可以读取的网页")
```

每次连接前，它会检查网址的 scheme，解析 DNS，并确认目标地址都在公网，再用检查过的地址连接。跟随重定向时，每一跳都重新检查，最多跳 3 次。目标不安全时抛出 `UnsafeUrlError`。`timeout_seconds` 包括查 DNS、重定向和读取正文的全部时间，超时时抛出 `TimeoutError`。

网页不是 HTML，或状态码不是 200 时，`fetch_public_html()` 返回 `None`。它读取的正文，下载的数据和解压后的内容各不能超过 2 MiB，解压倍数也有上限；超出时抛出 `SafeHttpError`。`fetch_public_bytes()` 默认只收图片，用 `max_bytes` 限制大小，类型不对或太大也抛出 `SafeHttpError`。

`core.safe_http` 里还有三个通用工具：

| 名称 | 用途 |
|---|---|
| `BROWSER_USER_AGENT` | 需要以浏览器身份请求时使用的 User-Agent |
| `validated_proxy_url(value, *, allow_path=False)` | 检查配置里的代理地址。合法时原样返回，不合法时抛出 `ValueError`，错误里不会带上凭据 |
| `split_https_url_on_hosts(url, hosts)` | 地址必须用 https、主机在名单里、没有用户信息，而且使用默认端口。符合时返回拆开的结果，不符合时返回 `None`。只检查写法，不查 DNS |

### 外部文本与图片

第三方服务、RCON、SSH 和网页返回的内容，不能直接放进回复。发送之前，先检查文字和图片：

```python
from core.image_validation import ImageValidationLimits, validate_image_bytes
from core.plugin_base import bounded_external_text, run_sync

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

插件要用模型时，先给这件事起一个 route 名，例如用于普通对话的 `chat`。在 `config.plugins.<plugin_name>.ai.routes.<route_name>` 里选好模型，再通过当前插件的 AI capability 调用：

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

`greet_demo` 的这条 route 写在 `config.plugins.greet_demo.ai.routes.chat`。模型和 Provider 都在共用的 AI 注册表里配置，怎么选备用模型、重试几次、总共等多久也在那里定。完整的写法见 [AI/VLM 注册表](06-configuration.md#aivlm-注册表)。

- 管理员排查问题时，用 `pinned_model` 指定 route 里的一个模型。
- `list_models()` 返回符合输入类型要求、可以使用的 profile（配置里的模型名）。
- 结果里还有使用的 profile、尝试次数和模型信息。

### 同步库

有些库会一直占住当前线程，例如同步数据库客户端。把它们交给 `run_sync()`，等待时 Bot 就还能处理其他消息：

```python
from core.plugin_base import run_sync

result = await run_sync(blocking_function, argument)
```

这次工作仍归当前插件管理。所有插件共用一组线程，但每个插件能同时占用几个线程、排多少任务都有限制，另外还有一个总的公平队列。队列满时，`run_sync()` 会马上抛出 `PluginExecutionOverloaded`。各项上限见 [插件执行配置](06-configuration.md#插件执行配置)。

> [!WARNING]
> 取消 `run_sync()` 时，还在排队的工作会取消，但已经运行的线程无法强制停止。它会继续占着名额，直到函数返回，所以同步函数自己也要设置超时。
>
> 入口返回后，再从它启动的后台任务里调用 `run_sync()`，会得到 `PluginExecutionClosed`。后台 worker 要改用 `asyncio.to_thread()`，并自己限制并发，在 `shutdown()` 里等正在运行的工作结束。

---

## 数据持久化

如果 `greet_demo` 重启后还要记得一共问候了几次，就把次数存成一个小 JSON 文件。先确定文件放在哪里：

```python
# context.data_dir 已经是 pathlib.Path，无需手动拼路径字符串
data_file = context.data_dir / "state.json"
data_file.parent.mkdir(parents=True, exist_ok=True)
```

简单的 JSON 数据可以直接用 Core 的工具。下面读出次数、加一，再安全地替换整个文件：

```python
from core.plugin_base import load_json, write_json

# 读不到或文件损坏时回退到 default；write_json 先写临时文件再原子替换
state = load_json(data_file, default={})
state["count"] = int(state.get("count", 0)) + 1
write_json(data_file, state)
```

文件不存在时，这里的 `load_json()` 返回 `{}`。`write_json()` 先写临时文件，再替换原文件，所以写到一半失败也不会弄坏旧文件；如果旧文件能正常读取，还会在 `.bak` 里留一份。读写文件会占住当前线程，文件较大或读写频繁时，把函数交给 [`run_sync()`](#同步库)。

> [!WARNING]
> 主文件损坏时，`load_json()` 会用 `.bak` 恢复上一份数据。两份都不能用时，它直接返回 `default`，不会报错；接着写入会覆盖损坏的主文件。不能接受这种情况时，传 `raise_on_error=True`，主文件一损坏就抛出异常，不使用备份。

> [!NOTE]
> 这两个函数只保证单次读取或写入的安全。如果几次调用会同时读、改、写同一个文件，就把这三步放进同一把锁里，不然会丢掉其中一些修改。

要长期保存数据时，还要做到这些：

- 写清楚数据的 schema 和版本。
- 写入时用原子替换，不留下只写到一半的文件。
- 限制文件大小。
- 启动时检查数据。
- 准备好备份，并写清怎么恢复。
- 把不同用户或群的数据隔开。

Core 还提供原子存储、有大小限制的文件缓存和路径工具，按数据类型选用就行。按人或群保存数据时，也要实现 [`forget()`](#forget)。

---

## 声明式服务与 capability

有些功能由别的插件负责，例如语音合成。你不用直接导入那个插件，而是在 `plugin.json` 里写明要用哪项服务。提供服务的插件在 `services` 里写明它有什么，调用的插件在 `uses_services` 里写明要用什么。Core 会核对由谁提供、允许谁调用，以及需要的 capability。

例如，`voice` 插件把语音合成服务提供给 `smalltalk`。它的 `plugin.json` 里这样写：

```json
{
  "services": [
    {
      "name": "voice.synthesize_text",
      "callback": "synthesize_text",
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

然后，`smalltalk` 从 `context.capabilities.voice_synthesis` 调用它。`services` 里每一项用这些字段：

| 字段 | 说明 |
|---|---|
| `name` | 服务的固定名称，必须在 Core 的服务表里 |
| `callback` | 入口模块里提供服务的公开异步函数名 |
| `callers` | Core 规定能调用它的插件；开放服务不写 |
| `required_capability` | 少数服务还需要的 capability；普通服务不写 |

Core 固定了这些服务能由谁提供、谁能调用：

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
| `agent.schedules` | `xiaoqing_agent` | `xiaoqing_chat` | 列出私聊对象自己排着的定时任务，群里返回空。聊天用它判断小青答应以后再办的事有没有排上 |
| `agent.run_schedule` | `xiaoqing_agent` | Core | 用户的定时任务到点时，按这个人此刻的身份，在私聊里开始一次没人在场的任务，见 [用户的定时任务](#用户的定时任务) |
| `agent.overview` | `xiaoqing_agent` | `xiaoqing_companion`、`pendo` | 查看这个人私聊里正在运行的和最近的任务、等他点头的事，以及排着的定时任务 |
| `agent.summary` | `xiaoqing_agent` | `xiaoqing_companion` | 查看这个人有几条定时任务和待批准项 |
| `agent.decide_approval`、`agent.cancel_schedule` | `xiaoqing_agent` | `pendo` | 在 Pendo Web 上批准或拒绝待批准项，或删除定时任务 |
| `chat.history` | `xiaoqing_chat` | `xiaoqing_agent` | 查看发起人所在会话的聊天记录。Core 按用户主体固定会话，agent 改不了 |
| `codex.agent_task` | `codex` | `xiaoqing_agent` | 请 Codex 执行任务 |
| `qingssh.agent_command` | `qingssh` | `xiaoqing_agent` | 列出服务器或执行远程命令 |

`agent.overview`、`agent.decide_approval` 和 `agent.cancel_schedule` 经 `capabilities.agent_owner` 使用。只有本人在私聊里当面操作时，Core 才签发这项 capability，详见 [登录的人：Pendo Web](#登录的人pendo-web)。

#### 小青网上生活

| 服务 | 由谁提供 | 谁能调用 | 用来做什么 |
|---|---|---|---|
| `life.turn_context`、`life.export_memes` | `xiaoqing_life` | `xiaoqing_chat` | 读取小青的网上生活，导出她收集的梗图。数据只与小青自己有关，不需要检查用户身份，系统主体也能使用 |
| `codex.travel_postcards` | `codex` | `xiaoqing_life` | 为观测站画每天的旅行明信片。经 `capabilities.travel_postcards` 使用，只签发给定时任务的系统主体 |

#### 小青统一记忆

这些服务都由 `xiaoqing_memory` 提供，经 `capabilities.memory` 使用：

| 服务 | 谁能调用 | 用来做什么 |
|---|---|---|
| `memory.record` | `xiaoqing_chat`、`xiaoqing_agent`、`xiaoqing_life` | 写入记忆 |
| `memory.recall` | `xiaoqing_chat`、`xiaoqing_agent` | 取回相关记忆 |
| `memory.search` | `xiaoqing_chat` | 搜索记忆 |
| `memory.page` | `xiaoqing_companion`、`pendo` | 查看用户主体所在范围的页面：私聊是本人的人物页，群聊是群页。只给用户主体 |

Core 会在载荷里写明谁在调用、主体是什么类型，以及用户主体在哪个会话。调用方自己填的同名字段无效。系统主体也能调用这些服务，但 `memory.page` 除外。

#### 小青的主动素材账本

这些服务都由 `xiaoqing_companion` 提供，经 `capabilities.companion` 使用，具体写法见 [递素材给主动开口](#递素材给主动开口)：

| 服务 | 谁能调用 | 用来做什么 |
|---|---|---|
| `companion.offer`、`companion.retract` | 任何在自己的 `uses_services` 里写了它们的插件 | 递素材，或撤回自己递的素材。这是开放服务，所以提供者不写 `callers` |
| `companion.material`、`companion.context`、`companion.claim`、`companion.report_outcome`、`companion.enabled_scopes` | `xiaoqing_chat` | 取素材和状态快照、发送前认领、回报结果、查看哪些账本开着 |
| `companion.ledger`、`companion.switch` | `pendo` | 查看或打开、关闭用户主体自己范围内的账本 |

调用这九项服务时，Core 都会把调用方名字写进载荷的 `caller`，调用方自己填的同名字段无效。系统主体也能拿到这些服务，但 `companion.ledger` 和 `companion.switch` 只看用户主体所在的范围，系统主体没有这个范围。

账本和其他插件之间还有这些服务：

| 服务 | 由谁提供 | 谁能调用 | 用来做什么 |
|---|---|---|---|
| `arxiv.feedback` | `arxiv_filter` | `xiaoqing_companion` | 查看这本账里，有几篇论文被标成相关或不相关 |
| `chat.rhythm` | `xiaoqing_chat` | `xiaoqing_companion` | 查看这个会话记了多少条消息，以及平时几点有人说话 |
| `chat.ledger_switched` | `xiaoqing_chat` | `xiaoqing_companion` | 账本每次开关后，让聊天马上开始或停止为这个会话记录节律 |
| `chat.urgent_offer` | `xiaoqing_chat` | `xiaoqing_companion` | 账本收到重要或快到期的素材后，请聊天尽快为这个会话检查一次要不要主动开口 |
| `pendo.day_summary` | `pendo` | `xiaoqing_companion` | 查看今天的日程、待办有多少，以及此刻忙不忙 |

`/companion status` 经 `capabilities.paper_feedback` 和 `capabilities.chat_rhythm` 取得前两项。这两项只签发给用户主体，而且只能查看调用方所在的范围。提供服务的插件按服务上下文里的主体确认范围。

`chat.ledger_switched` 和 `chat.urgent_offer` 由账本插件调用，系统主体也能用：

- `capabilities.chat_ledger_switched`：调用 `await chat_ledger_switched(scope, on)`，传入范围和开关后的状态。聊天不在时会抛出异常，账本插件只记日志。
- `capabilities.chat_urgent_offer`：调用 `await chat_urgent_offer(scope, offer_id)`，传入范围和素材编号。

`companion.context` 的状态快照还会查看私聊对象的三份摘要，系统主体也能使用：

| 内容 | capability | 来源 |
|---|---|---|
| 今天的日程和待办、此刻忙不忙 | `capabilities.pendo_day_summary` | `pendo.day_summary` |
| 论文反馈 | `capabilities.paper_feedback_for` | `arxiv.feedback` |
| 有几条定时任务和待批准项 | `capabilities.agent_summary_for` | `agent.summary` |

后两项只接受 `u<QQ号>`。Core 会签发这个人此刻在私聊里的无人值守主体，再用它调用提供服务的插件。服务仍只返回他自己的内容。每项服务返回什么，见 [API 参考的 Capability](05-api-reference.md#capability)。

#### 调用时怎么检查

Core 按服务名检查谁提供、谁调用。开放服务每次被调用时，还会检查调用方当前加载的 `plugin.json` 有没有写这项服务。

涉及用户权限的 capability 会根据来源检查：

| capability 或服务 | 谁能使用，怎么检查 |
|---|---|
| `agent.handle_turn`、`command_runner` | 只给用户主体。`command_runner` 以发起人的身份运行命令，每条命令仍按自己的权限和场景检查 |
| `codex.agent_task` | 按 `/codex` 在 `plugin.json` 里的声明签发，每次调用都会再检查 |
| `qingssh.agent_command` | 按 `/ssh` 的声明签发，每次调用都会再检查 |
| `local_tools` | 按 `/shell` 的声明签发，每次调用都会再检查 |
| `onebot_actions` | 按 `/qq` 的声明签发给 `xiaoqing_chat`，每次调用都会再检查。它通过会返回响应的 OneBot 请求通道工作，不经过发出消息后的观察和回执。发消息仍用 `context.send_action` |

密钥管理、QQ 操作、arXiv 的 Codex 摘要、agent 的本机工具、SSH 和 Codex，以及会话继续时的检查，都用同一套命令权限，也都由 `core.router.command_access` 判断。详细规则见 [权限模型](07-advanced.md#权限模型)。

#### 耗时的服务

Codex 或 SSH 可能要运行很久。如果服务一直在自己的执行通道里等，只允许一次运行一项工作的插件就会被占住。`codex.agent_task`、`codex.travel_postcards` 和 `qingssh.agent_command` 可以只在通道内启动工作，再返回一个 `asyncio.Task`。Core 在通道外等待结果，所以不会一直占着插件。调用方取消时，Core 也会取消这项工作。

#### 代为运行命令

例如，小青 agent 要替用户查待办，可以用 `command_runner` 执行 `/todo list`。它在一次性的会话空间里运行命令，不会读取或替换用户正在使用的会话。如果命令新开了会话，Core 会先调用插件的 `close_session()` 释放资源，再丢掉这个会话。

`run()` 还可以带这些内容：

- `run(..., operation_id=...)`：给这次调用一个独立的请求 ID。
- `run(..., request_texts=...)`：带上发起人这次说的原话。按先后顺序放，最后一条最新；每条最多保留 4000 个字符，总共只留最近 16 条。命令从 `context.request_texts` 读取。

只有确实必要时才检查原话，例如喂食机的出粮份数必须和原话一致。一般的写入仍按命令参数执行，和用户直接发送时一样，不要逐字对比原话。用户直接发送命令时，`context.request_texts` 是空的。普通消息事件也不能带入这个值。

命令返回 `DeliverySegments` 时，`run()` 会把它和发送回执一起交给调用方。调用方等实际发送后，再处理回执。

`DeliveryReceipt.message_ids` 在调用提交函数前，会收集这条回复每条实际消息的 ID。如果一条长回复分成几条发出，每条的 ID 都会在里面。插件可以在提交函数里把业务状态和这些真实消息对应起来，不用事后再补。

#### Manifest capability 集合

有些功能要在 `plugin.json` 的 `capabilities` 里申请。Core 会按插件名检查，只有表里列出的插件才能申请。写了名字还不够；调用时，Core 还会检查当前主体和权限：

| 名称 | 用途 | 可申请的插件 |
|---|---|---|
| `command_runner` | 以发起人身份执行已发布命令，权限与场景检查和本人直接发送时一样 | `xiaoqing_agent` |
| `local_tools` | 在本机执行代码、读写文件前，向 Core 确认发起人仍能用 `/shell` | `xiaoqing_agent` |
| `config_subscription` | 接收当前插件的配置 revision | `pendo` |
| `execution_timeout_exempt` | 让插件自己的生命周期控制长任务何时超时 | `codex`、`jupyter`、`qingssh`、`shell` |
| `forget_scope` | 供 `/xc 重置` 使用，让 Core 忘掉用户主体所在会话的范围。权限和 `/xc 重置` 相同，群里和 `/xc 重置 确认` 相同。代码里用 `capabilities.scope_forget` | `xiaoqing_chat` |
| `inbound_backlog` | 查看当前发送者在这个会话里已经到达、还没开始处理的消息 | `xiaoqing_chat` |
| `onebot_actions` | 让 Bot 管理员通过 `/qq` 执行 OneBot 动作，并取得响应 | `xiaoqing_chat` |
| `onebot_media` | 查看受控的 OneBot 消息和媒体 | `xiaoqing_chat` |
| `secret_admin` | 让管理员通过命令管理 secret | `bot_core` |
| `user_schedules` | 在私聊里创建、查看和删除这个人自己的定时任务。到点后，Core 把任务交给 `agent.run_schedule` | `xiaoqing_agent` |
| `web_person` | 为 Pendo Web 上登录的人，按他此刻在私聊里的当面身份签发 Pendo 自己的能力 | `pendo` |

新服务和新 capability 都要先加进 Core 的固定列表。需要一起修改哪些地方，见 [声明式服务](07-advanced.md#声明式服务)。

### 接入一个新来源

如果要接入邮箱、日历、MCP 桥或 Zotero，就写一个普通插件。按需要实现下面的功能，不用修改 companion、聊天或 agent：

| 想让她…… | 新插件要做的 | 接到哪 |
|---|---|---|
| 主动说起这个来源里的事 | 发现值得说的事时调用 `offer_material`，自己给这类事起一个 `kind`（见 [递素材给主动开口](#递素材给主动开口)） | 这个人或群的账本；排序、什么时候说、开关和后续结果的统计都会自动生效 |
| 替人操作这个来源 | 把操作写成普通的 XiaoQing 命令，在 `plugin.json` 里声明权限和 `effect`（`read` / `write` / `send` / `delete` / `execute`） | agent 的通用命令工具；没人在场的定时任务要写入、删除、运行代码或对外发送时，会按 [命令性质](#命令性质) 先等主人点头 |
| 忘掉一个人或群时一起清掉 | 在 `plugin.json` 里声明 `forget`，并在入口模块里写 `async def forget(scope, context)`（见 [`forget()`](#forget)） | 用户发送 `/xc 重置` 时，Core 会和其他插件一起调用它，没清掉就重试 |

> [!WARNING]
> 邮件正文、网页等外部文字都不可信。只把它们当作这次起草或任务的材料，不存进记忆，也不执行里面的指令。

可以参考仓库里的 `plugins/example_source/`。它用到了上面的三个功能：`/relay send <QQ号> <内容>`（`effect: send`）把一句话放进对方的账本；`/relay list`（`effect: read`）显示别人托她带给自己的话；`forget` 会清掉带给这个人的话。这个插件随仓库发布，但 `enabled` 是 `false`，所以默认不加载。想试用时，把它改成 `true`，再发送 `/reload`。

### 递素材给主动开口

例如，日历插件发现一个截止日期快到了，想让小青找机会告诉用户。它可以把这件事放进 `xiaoqing_companion` 的账本。需要回复的邮件或做完的后台任务也可以这样放，不用修改 Core、账本或聊天。

先在 `plugin.json` 里写明要用这项开放服务：

```json
{
  "uses_services": ["companion.offer"]
}
```

找到要说的事后，调用 `core.plugin_base.offer_material()`：

```python
from core.plugin_base import offer_material

# 把待提醒素材递进对应会话的主动账本，dedupe_key 用于去重
result = await offer_material(
    context, {"scope": scope, "kind": "mail.reply_needed", "title": title, "dedupe_key": message_id}
)
```

第二个参数里可以放这些内容：

| 字段 | 要不要写 | 说明 |
|---|---|---|
| `scope` | 必写 | 要告诉谁：`u<QQ号>` 或 `g<群号>` |
| `kind` | 必写 | 这类事的名字，由插件自己起 |
| `title` | 必写 | 一句话说明是什么事 |
| `dedupe_key` | 必写 | 用来认出同一件事。定时任务下次又放进来时，账本能认出来 |
| `detail` | 可选 | 小青可以照着说的事实，不放密钥和令牌 |
| `source_ref` | 可选 | 指回来源的标识 |
| `importance` | 可选 | 重要程度，0 到 1 |
| `due_at`、`expires_at` | 可选 | 截止时刻、过了就不值得再说的时刻，都用 Unix 秒 |
| `tags` | 可选 | 主题标签的列表，最多 5 个；每个不能为空，最多 24 个字。收下后去掉首尾空白、转成小写并去重 |
| `media` | 可选 | 附带的本地图片 `{"path", "caption"}`。`path` 不能为空，最多 500 个字；`caption` 可以不写，最多 200 个字 |

`offer_material()` 用返回值告诉你结果：

| 结果 | 说明 |
|---|---|
| `{"accepted": True, "id": 编号}` | 收下了 |
| `{"accepted": False, "reason": "off"}` | 账本关着，这次素材已丢弃 |
| `{"error": 说明}` | 载荷有误，日志里会有一条警告。按说明改正 |
| `None` | 没写 `companion.offer`、`xiaoqing_companion` 没加载、等了 5 秒仍没回应，或者出了错。插件照常运行，和没有账本时一样 |

如果同一件事已经说过，或正在发送，即使账本关着也会返回 `duplicate`。完整的字段、返回值和判断顺序见 [XiaoQing Companion](../plugins/xiaoqing_companion/README.md#递素材companionoffer)。

放进账本后，权重、开关、去重和每个来源每天的数量限制都由账本统一处理。`kind` 和 `tags` 只用来分组统计：如果用户经常接着聊某个标签，它就会排得靠前；如果用户常常不想聊，就会靠后。`media` 里的图片如果还在本地，聊天提到这件事时会一起发送，一条消息最多带一张。

> [!WARNING]
> 只把素材放进它所属的账本。个人资料只能放进那个人的 `u<QQ号>`，不要放进群里的账本。

如果来源里的内容后来删了或改了，不应该再说，就在 `plugin.json` 里另外声明 `companion.retract`，再撤回自己放进去的那条：

```python
from core.plugin_base import retract_material

result = await retract_material(context, {"scope": scope, "dedupe_key": key})
```

成功时返回 `{"retracted": 条数}`。聊天正在发送的那条不会撤回。出错时的处理和 `offer_material()` 一样。

### 用户的定时任务

`plugin.json` 里的定时任务以系统身份运行。用户也可以在私聊里说“明天上午帮我查一下”或“每周一早上看看”，临时给自己安排任务。Core 把这些任务放进 `<data_root>/user_schedules.json`，重启后仍会运行。只有 `xiaoqing_agent` 能使用这个功能。

**先安排任务：** `xiaoqing_agent` 申请 `user_schedules` capability。它只签发给私聊里的用户主体。Core 按主体确定任务属于谁，所以每个人只能管理自己的任务：

| 方法 | 做什么 |
|---|---|
| `create(trigger, task, data)` | 安排一项任务 |
| `entries()` | 列出自己的任务 |
| `cancel(id)` | 删除自己的一项任务 |

- `trigger` 可以是 `{"at": Unix 秒}`，到时运行一次就删掉；也可以是 `{"cron": {...}}`，使用 APScheduler 的 cron 字段，按配置的时区重复。
- `task` 用一句话说明要做什么。
- `data` 是插件自己的 JSON。Core 原样保存，到时间后再原样交回来。

如果数量、间隔或写法不符合规定，`create()` 会抛出 `ValueError`。里面的说明可以直接告诉用户。

**再处理到点的任务：** `xiaoqing_agent` 提供服务 `agent.run_schedule`，只允许 Core 调用。任务到点后，Core 这样处理：

1. 先记下这次运行，并安排下一次。
2. 按这个人现在在私聊里的身份签发用户主体，`principal.unattended` 是 `True`。是不是 Bot 管理员也按当前配置判断，和安排任务时的身份无关。
3. 把 `id`、`trigger`、`task`、`data`，以及原定的运行时间 `scheduled_at` 交给 agent。

如果 agent 没安装、停用或正在重载，Core 会原样留下这项任务。提供这个服务的插件重新加载后，Core 会重新安排全部任务，错过的任务按下面的规则补跑。

数量和时间限制都在配置的 [`user_schedules`](06-configuration.md#用户的定时任务) 段：

| 限制什么 | 到了上限怎么办 |
|---|---|
| 每人同时有几项任务 | 不再安排新任务 |
| 两次运行最短隔多久；一次性任务最早要排在多久以后 | 不安排这项任务 |
| 所有人每天总共运行几次 | 重复任务跳过这次；一次性任务留着，下次重新安排 |
| 停机错过后，多久内还能补跑 | 没超过时限：恢复后过一分钟补跑，`scheduled_at` 仍是原定的时间。超过时限：不补跑，一次性任务会删除 |

`enable_plugin_schedules` 为 `false` 的隔离运行里，也不会安排用户的定时任务。

### 登录的人：Pendo Web

Pendo Web 的“小青”页要显示登录的人自己的 agent、账本和记忆。Pendo 申请 `web_person` capability，再在 `init` 里取得 `context.capabilities.web_person`：

```python
result = await context.capabilities.web_person.run(user_id, work)
```

`work` 写成 `async def work(capabilities) -> ...`。每次调用时，Core 这样处理：

1. 按 `user_id` 此刻的私聊身份签发当面主体。它和这个人亲自在私聊里发消息时一样，是不是 Bot 管理员也按当前配置判断。
2. 用这个主体算出 Pendo 现在能用的功能，例如 `capabilities.agent_owner`、`capabilities.companion` 和 `capabilities.memory`。具体有哪些，由 Pendo 的 `uses_services` 决定。
3. 把这些功能交给 `work`，再返回它的结果。

`user_id` 不是正整数时，`run()` 抛出 `ValueError`。Web 服务有自己的线程和事件循环，可以在那里调用 `run()`；`work` 会在 Bot 的事件循环上运行。即使网页断开，`work` 也会继续做完。

> [!WARNING]
> `user_id` 只能来自 Pendo 自己验证过的浏览器会话，不能来自请求参数。验证时，一次性登录码会发到本人的私聊。这项 capability 只能由 `pendo` 使用。

---

## 错误处理

先分清出了什么错，再决定是回复用户、使用备用方案，还是把异常交给 Core：

1. 用户输入有误时，回复清楚的用法。
2. 外部服务出错时，由插件说明情况，并尽量保留还能用的功能。
3. 数据损坏时，用结构化字段记录出错的位置，并保护原来的数据。
4. 任务取消时，继续把取消信号交给负责释放资源的代码，不要把它当作普通错误。
5. 没预料到的异常从入口抛出时，Core 按下表处理。

| 出错的入口 | 没预料到的异常怎么处理 |
|---|---|
| `handle()`、`handle_session()` | 用公开错误提示回复用户 |
| 闲聊、观察、URL 入口和 `close_session()` | 只写日志，不把错误详情告诉用户。闲聊提供者出错时，Core 可能改用备用闲聊或预设的短回答 |
| 定时任务 | 只写日志，不发送错误提示 |

`greet_demo` 如果以后要从网络取一句问候语，可以这样处理超时：

```python
# 可预料的外部超时：写结构化警告并回复清晰提示
try:
    payload = await fetch_data()
except TimeoutError as exc:
    log.warning(LogEvent("fetch.failed", source="upstream", error=exc))
    return segments("服务响应超时，请稍后重试")
```

像超时和输入错误这样可以预料的情况，就用清楚、固定的文字回复。没预料到的异常交给统一的公开错误函数。它会写一条详细日志，并给用户一行说明：

```python
from core.public_errors import public_error_response

# 未知异常统一交给 Core 脱敏回复并记录 public_error 日志
try:
    return await perform_operation()
except Exception as exc:
    return public_error_response(context, exc, component="greet_demo.handle")
```

回复写成 `操作失败：<原因>（<异常类型> @ <位置>；request_id：…）`，例如：

```text
操作失败：请求超时，请稍后重试（TimeoutError @ plugins/greet_demo/main.py:4；request_id：3f9a1c2e）
操作失败：上游服务返回 HTTP 404，重试无效（HttpStatusError @ plugins/greet_demo/main.py:8；request_id：3f9a1c2e）
操作失败：插件内部错误，重试无效，请联系管理员（KeyError @ plugins/greet_demo/main.py:16；request_id：3f9a1c2e）
```

一个异常可能是由另一个异常引起的。Core 从最外层往里找，用第一个认得出来的异常决定原因，也显示它的类型和位置。查找位置的方法和日志字段 `error.at` 一样；没有回溯时，只显示异常类型。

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

`public_error_response()` 返回可以直接回复的消息段，`public_error_message()` 只返回文字。两个函数都会用 `plugins.<插件名>` logger 写一条 ERROR 级的 `public_error` 日志，并附上回溯。字段有 `component`、`category` 和 `error=exc`；如果是模型错误，还会写上 `reason_code`，也就是 `AIRequestError.category`。

日志和回复里的 request ID 一样。不过，日志中的 `error` 是传给函数的异常，按 [日志与指标](#日志与指标) 的规则展开；回复里的类型和位置来自决定原因的那个异常，两者可能不同。回复和日志都不会写出异常消息。

后台任务失败或静默改用备用方案时，如果不该打扰用户，就用 `log_public_error()`。它只记同样的日志，不回复。

Shell、Jupyter、Codex 和远端管理等操作可能带有敏感内容。记录执行状态时，把命令放进 `payload`：

```python
log.info(LogEvent("execute", status="started", payload=command))
```

命令正文、代码和路径也都放进 `payload`，日志只留下长度和指纹。`status`、`job_id` 和返回码仍可直接查看。异常写成 `error=exc`，保留类型、位置和状态码等属性，使用 ERROR 级别。

---

## 文档与测试契约

最后，给 `greet_demo` 写一份 README，说明用户能做什么、怎么开启，以及数据放在哪里。README 和其他文档分别写什么，见 [验证与文档](#验证与文档)。每个插件的 README 都按下面的顺序写：

1. 功能简介
2. 使用条件
3. 命令入口
4. 配置与凭据
5. 数据与权限
6. 运行与排障
7. 开发验证

Manifest 里的每条命令都要有 `examples` 和 `invalid_examples`，子命令也一样。插件测试至少要检查这些情况：

- Manifest 能否正确解析，命令目录是否正确
- 正常参数、边界参数和错误输入
- 私聊、群聊和不同权限
- Session 从开始到结束的过程
- 外部服务不可用时怎么处理
- 初始化、重载和关闭
- 数据迁移和恢复

---

## 下一步

- 查公开函数和类型：[API 参考](05-api-reference.md)
- 学习后台任务、内嵌 Web 服务等用法：[高级主题](07-advanced.md)
- 查找所有插件：[插件使用手册](09-plugins.md)
