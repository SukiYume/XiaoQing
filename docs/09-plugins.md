# 📦 09 - 插件使用手册

中文 | [English](en/09-plugins.md)

想让小青做什么，就在这里找对应的插件。每个插件先说能帮你做什么，再给常用命令和你会看到的结果，最后是配置、权限和边界。你的实例可能只加载了一部分插件：在 QQ 里发 `/plugins` 看本机加载了哪些，发 `/help <命令>` 看当前版本接受的用法和别名。

> [!TIP]
> 还没跑起来时，先看[快速开始](01-getting-started.md)。要改配置时，先看[生效矩阵](06-configuration.md#生效矩阵)，了解哪些改动发 `/reload` 就生效，哪些要重启。

---

## ⌨️ 使用帮助目录

忘了命令怎么写时，可以直接在 QQ 里逐层查：

```text
/help
/help <插件名>
/help <命令路径>
/help <稳定命令 code>
/help search <关键词>
/help json <插件名>
```

| 你查的是 | 你会看到 |
|---|---|
| 总览（`/help`） | 各插件的名字、命令数、主要入口和一句话说明 |
| 插件（`/help pendo`） | 这个插件的一级入口 |
| 还有下级的命令（`/help pendo todo`） | 它的直接子命令 |
| 最末一级命令（`/help pendo todo add`） | 完整用法、别名、正确示例、错误示例、谁能用、在哪里能用，以及它的命令码 |
| 关键词（`/help search 提醒`） | 匹配到的命令 |
| JSON（`/help json pendo`） | 给程序读的结构化目录 |

命令码（`code`）是一条命令固定的标识，例如 `pendo.pendo.todo.add`，可以直接用来查询。一页放不下时，在末尾加 `page N` 翻页。下面几条可以直接试：

```text
/help pendo
/help pendo todo
/help pendo todo add
/help minecraft
/help shell
```

### 读懂插件条目

`/plugins` 只列出当前进程已经加载的插件。条目里提到的配置写在这三个地方：

| 配置 | 写在哪里 |
|---|---|
| 公开配置 | `config.plugins.<plugin_name>` |
| 密码、token 等凭据 | `secrets.plugins.<plugin_name>` |
| AI 功能按什么顺序用哪些模型（AI route） | `config.plugins.<plugin_name>.ai.routes` |

开头的 `config.` 和 `secrets.` 分别指 `config/config.json` 和 `config/secrets.json` 这两个文件。例如 `secrets.plugins.chat.token` 就是 `config/secrets.json` 里 `plugins` 下 `chat` 的 `token`。没写这两个前缀的 `plugins.xxx` 都在 `config/config.json` 里。

权限分三档，上一档能用的命令，下一档也都能用：

| 说法 | 谁能用 |
|---|---|
| 公开、所有人 | 能和小青聊天的所有人 |
| 群管理员 | 当前群的群主和群管理员 |
| Bot 管理员 | `config/secrets.json` 的 `admin_user_ids` 里的 QQ 号 |

---

## 📌 Core 与个人管理

### `xiaoai`：米家设备与小爱桥接

在私聊里用一句话查询或控制家里的米家设备。只有 Bot 管理员能用：

```text
/米家 家里温湿度多少
/米家 关灯泡，开台灯
/米家 北京未来三天天气
```

**第一次使用**

1. 在实际运行小青的 Python 环境里安装依赖：`python -m pip install -e ".[xiaoai]"`，再发 `/reload`。
2. 私聊发 `/小爱 登录`，用米家 App 扫小青发来的二维码。
3. 小青列出音箱后，发 `/小爱 选择 1` 绑定第一台。
4. 要用自然语言，还得在 `plugins.xiaoai.ai.routes.plan` 里指定模型。`设备`、`能力` 和结构化调用不需要模型。

**常用命令**

| 命令 | 结果 |
|---|---|
| `/米家 <自然语言>` | 按你的话查询或操作设备 |
| `/米家 设备` | 列出设备名称和在线状态，设备重名时同时显示编号 |
| `/米家 能力 <编号>` | 列出一台设备能查、能设置和能执行的功能，也可以写设备名 |
| `/米家 天气城市 北京` | 记住默认城市，之后查天气可以省略城市 |
| `/米家 份量 <编号> 10` | 记住喂食器每份约 10 克 |

插件会自动整理每台设备在 MIoT（米家的设备规格）里公开的属性、动作和事件。需要精确控制时可以用结构化调用。小青 Agent 也通过这些命令帮你查询和操作设备。

**能做到哪一步**

- 温湿度直接读传感器，天气来自 Open-Meteo。
- 红外灯泡只支持开关。红外空调支持开关、模式、温度、风速和扫风。其中一部分（指定风速档位和扫风）由小爱音箱静默转发，回复会标明“待确认”。红外设备不回报状态，实际效果要到现场核对。
- 插件每 30 分钟检查一次授权并自动续期。需要重新登录时，小青会私聊提醒绑定的人。

操作前的检查、喂食器规则和排障见[米家插件说明](../plugins/xiaoai/README.md)。

### `bot_core`：Core 管理入口

所有人都可以用它查命令、看加载了哪些插件。Bot 管理员还可以在 QQ 里重载配置和插件、让小青在群里安静一会儿、管理密钥（secret）和查看运行指标。

**主要命令**

| 命令 | 场景与权限 | 功能 |
|---|---|---|
| `/help [查询] [page N]` | 公开 | 浏览或搜索命令目录 |
| `/help json [查询] [page N]` | 公开 | 返回结构化目录 |
| `/plugins` | 公开 | 查看已加载插件 |
| `/reload` | Bot 管理员 | 重载配置与插件，完成后通知结果与耗时 |
| `/闭嘴 [时长]` | Bot 管理员群聊 | 暂停当前群普通回复 |
| `/说话` | Bot 管理员群聊 | 恢复当前群普通回复 |
| `/set_secret <路径> <值>` | Bot 管理员私聊 | 更新已有 secret 路径 |
| `/get_secret <路径>` | Bot 管理员私聊 | 查看脱敏值或对象键名 |
| `/metrics` | Bot 管理员 | 查看运行时间、成功率、错误和慢插件 |

**重载**：发 `/reload` 后，你会先收到 `✅ 配置已重载，插件正在后台重载，完成后通知`。这时新配置已经发布，插件开始在后台重载。结束后，小青在同一个会话里再发一条消息，说明成功还是失败以及用了多久。

**让她安静**：`/闭嘴` 不写时长就是 10 分钟，也可以写 `30`（分钟）、`1.5h`、`2小时` 或 `30分钟`，最长 24 小时。安静期间，这个群里的普通聊天和链接预览都停下。命令、进行中的会话（例如猜数字）和只喊名字时的短应答照常。发 `/说话` 立刻恢复。

**管理密钥**

- 路径用点分开，例如 `plugins.signin.yingshijufeng.sid`。`/set_secret` 只能修改已经存在的路径，写入后发布一个新版本的配置。
- `/get_secret` 不显示原值，遮盖方式随值的类型而定：列表和对象只显示数量，12 个字符以上的字符串会露出首尾各 2 个字符。路径指向一个对象时，列出它下面的键名。
- 你也可以直接编辑 `secrets.json`，例如增加一个新路径。只改这一个文件且内容完整有效时，Core 先继续用原来的密钥，并私聊管理员哪些字段路径变了，消息里没有值。核对后发 `/reload` 确认，新内容才生效。

> [!WARNING]
> `/set_secret` 里的值会留在你和小青的 QQ 聊天记录里。聊天记录可能泄露时，请更换这个凭据。

重载、静音、密钥和指标都由 Core 的对应服务处理，插件自己不保存数据。全部别名、密钥值的写法和重载过程见 [Bot Core README](../plugins/bot_core/README.md)。

### `pendo`：个人时间与信息管理

在聊天里记日程、待办、笔记、日记和账目，到点收到提醒，也能搜索、导入和导出。想集中整理时打开 Web 控制台，想在 iPhone 主屏看一眼时用 Scriptable 小组件。所有人都能用，命令只在私聊里有效。每个 QQ 用户的数据互相隔离。

**快速入口**

```text
/pendo
/pendo help <event|todo|note|diary|ledger|search|settings|web>
/日程 ...
/待办 ...
/日记 ...
```

`/日程`、`/待办`、`/日记` 分别是 `/pendo event`、`/pendo todo`、`/pendo diary` 的快捷写法。可以先试这几条：

```text
/pendo event add 明天9点组会，提前30分钟提醒
/pendo todo add 写周报 plan:2030-05-01 cat:工作 p:2
/pendo ledger quick 35.5 午饭 cat:餐饮 account:微信
```

成功后会回复记下的内容和条目 ID，例如 `✅ 已添加待办`，后面是标题、计划日期和 ID。之后查看、修改和删除都用这个 ID。

**日程**

```text
/pendo event add <内容>
/pendo event record <JSON> [--force]
/pendo event list [today|tomorrow|week|month|year|YYYY-MM|start..end]
/pendo event view <id>
/pendo event edit <id> <内容>
/pendo event delete <id>
/pendo event reminders <list|set|delete|confirm> ...
```

新建日程用 `event add`，照平常说话写时间就行。时间和已有日程重叠时，插件先说明冲突，等你同意后再用它给出的 `event record` 命令创建。平时新建日程不用自己写 `event record`。

每周组会是重复日程。报名、截稿和开会放在一起的会议是多节点日程。这两种日程各有两种 ID：

- 集合 ID 代表整组日程，用它修改或删除会作用于整组。
- leaf ID 只代表其中的一次（occurrence）或一个节点。

重复日程写了总次数（规则里的 `COUNT`）时，次数按整个序列计算，不随查询的时间范围变化。

**待办**

```text
/pendo todo add [内容] [plan:YYYY-MM-DD] [deadline:YYYY-MM-DDTHH:MM]
/pendo todo list [today|open|done|cancelled|overdue|upcoming|inbox]
/pendo todo view <id>
/pendo todo done|cancel|undone <id>
/pendo todo edit <id> <字段>
/pendo todo delete <id|cat:分类>
```

`plan:` 是打算哪天做，`deadline:` 是最晚什么时候完成。只发 `todo add` 时，小青会依次问你内容和计划日期。写在一行里时，还可以带上提醒、分类、优先级和标签。

**笔记、日记与账本**

```text
/pendo note add|list|view|edit|append|tag|untag|link|delete ...
/pendo diary add|template|list|view|delete ...
/pendo ledger add|record|quick|list|view|edit|delete|summary ...
```

| 模块 | 可以记什么 |
|---|---|
| 笔记 | 正文、分类、标签、引用和关联条目 |
| 日记 | 同一天可以写多篇，支持模板回答、天气、地点、心情、评分和收藏 |
| 账本 | 收入、支出和转账，以及账户、商户、分类和日期，也可以按金额区间查询 |

账本按以分为单位的整数金额做统计。不同币种分开汇总：

- Web 统计默认看 CNY，也可以查指定的币种。接口返回的 `by_currency` 是按币种分好的结果。
- 聊天摘要、导出和小组件都保留币种标签。

**搜索、提醒与设置**

```text
/pendo search <关键词> [type=] [range=] [status=] [category=]
/pendo confirm <id>
/pendo snooze <id> <10m|1h|1d|HH:MM>
/pendo undo [1..5]
/pendo settings view
/pendo settings reminder on|off
/pendo settings timezone Asia/Shanghai
/pendo settings quiet_hours 23:00-07:00
/pendo settings daily_report 08:00
/pendo settings daily_briefing on|off
/pendo settings diary_remind 21:30
/pendo settings ai_consent on|off
```

| 命令或设置 | 作用 |
|---|---|
| `confirm`、`snooze` | 确认提醒；把提醒推迟一段时间，或推迟到某个时刻 |
| `undo` | 撤销最近一次修改或删除。操作快照保留 5 分钟，末尾的数字可以把范围缩小到最近 1～5 分钟 |
| `reminder`、`quiet_hours` | 开关提醒；设置免打扰时段。时段内的普通提醒推迟到时段结束，重要条目和本来就安排在这段时间里的日程照常提醒 |
| `timezone` | 你的时区 |
| `daily_briefing`、`daily_report` | 开关每日简报；设置简报时间 |
| `diary_remind` | 几点提醒你写日记 |
| `ai_consent` | 是否允许把日记正文发给外部 AI 分析，默认 `off` |

撤销删除会把条目和仍需执行的提醒一起恢复。

日程和待办里的时间按你设置的时区理解。如果你写了时区偏移，保存的就是那个真实时刻。提醒队列统一用 UTC。Web 表单会记住你打开的是哪个版本。保存前这条内容已经在别处改过时，页面会提示冲突并保留你的输入，刷新后可以接着改。

**提醒和简报会怎样到你这里**

- 日程和待办提醒始终私聊发给条目的所有者。一个提醒点第一次到点时，Pendo 除了发提醒，还会把这件事递进所有者私聊的 [`xiaoqing_companion` 主动素材账本](#xiaoqing_companion小青的主动素材账本)。
- 递过去的内容包括标题、时间、地点和备注，和别的日程重叠时也会注明。到期时刻是日程开始或待办截止。
- 每日简报也会递进账本。账本收下简报，或回答已经收过时，Pendo 就完成了当天的记录。小青可以在设定时刻之后的两小时内选用它。账本关着、拒收或不可用时，Pendo 直接发送模板简报。

**Web 与数据**

```text
/pendo web start|status|stop
/pendo web token
/pendo web widget-token
/pendo web widget-revoke
/pendo export ...
/pendo import
```

`web start` 和 `web stop` 会启动或停止大家共用的 Web 服务，只给 Bot 管理员。其他命令所有人都能用，领到和吊销的都是自己的凭据：

| 凭据 | 怎么得到 | 有效期与范围 |
|---|---|---|
| 一次性登录码 | `/pendo web token` | 7 天内可以兑换一次 |
| 浏览器会话 | 用登录码登录 | 从登录起 7 天，保存在 HttpOnly Cookie 里 |
| Widget Bearer Token | `/pendo web widget-token` | 365 天，只能访问 `/api/widget/*`。用 `/pendo web widget-revoke` 吊销 |

在 Web 的日程详情里，你可以逐条提前确认还没到期的提醒，也可以在原位置重新开启。提醒到期后，按钮会自动禁用。每次切换只影响当前用户、当前日程和你选的提醒点。

用 QQ 登录后，还可以在“小青”页看到自己的这些内容：

- 私聊里正在运行和最近的 Agent 任务。
- 等你点头的待批准项。同意后，按保存的原样执行一次，也可以选择不要。
- 排着的定时任务，可以删除。
- 主动素材账本的开关、收件箱和各类素材的结局。
- 小青记着的关于你的那一页记忆。

这些内容不存在 Pendo 里。每次请求时，Core 都以你此刻在私聊里的身份向 `xiaoqing_agent`、`xiaoqing_companion` 和 `xiaoqing_memory` 取。某个插件不在时，对应的那一块显示不可用。演示空间没有这一页。

Scriptable 主屏小组件最多显示 5 条日程，Web 地址和 Widget Token 写在脚本顶部。脚本默认只显示小组件。想在日历 App 里看所有年份的日程，可以使用 Web 设置里的私有 .ics 订阅链接。你也可以开启脚本写日历，每次同步至少从 30 天前覆盖到 30 天后。补齐漏掉的日期、更新和清理事件的规则见 [Scriptable 指南](pendo-scriptable-widget.md)。

提醒、每日简报、日记提示、待办顺延和财务摘要以 Core 的 `targeted` 方式私聊所属用户。清理操作日志和演示数据的任务用 `silent` 方式运行，不发消息。登录凭据的摘要、浏览器会话、Widget 登记和全部业务数据都在 `data/pendo/pendo.db`。完整的时间规则和字段见 [Pendo README](../plugins/pendo/README.md)，表结构、投递确认和重试见 [Pendo 架构](../plugins/pendo/ARCHITECTURE.md)。

---

## 🎨 智能聊天与语音

小青这个角色由五个插件一起组成。你平时只需要和她聊天，其余四个在背后提供素材、记忆或办事能力：

| 插件 | 负责什么 |
|---|---|
| `xiaoqing_chat` | 和大家聊天，决定什么时候说、怎么说 |
| `xiaoqing_agent` | 有人请她做事时动手完成 |
| `xiaoqing_life` | 空闲时自己上网，留下见闻 |
| `xiaoqing_memory` | 记住人、群和她自己的事 |
| `xiaoqing_companion` | 替每个人、每个群记下各插件递来、可以主动说起的事，供聊天主动开口时选用 |

下面逐个说明怎么开启、怎么用和各自的边界。它们之间的分工、服务和数据归属见[系统架构的小青运行时](02-architecture.md#-小青运行时)，每项服务和 capability（Core 签发给插件的能力）由谁使用见[声明式服务与 capability](03-plugin-development.md#-声明式服务与-capability)。

### `xiaoqing_chat`：拟人聊天运行时

XiaoQing Chat 让小青像普通群友一样参与群聊和私聊。她会判断什么时候接话、接谁的话，看得懂图片和表情包，记得群友说过的事，也会学习本群的说法和黑话。候选回复发出前都要过本地规则，有风险信号的再由独立模型审查。角色的名字由 `bot_name` 决定。

Core 把闲聊交给哪个插件处理，由 `smalltalk_provider` 决定。设成 `xiaoqing_chat` 后，普通聊天就由她接。你也可以用 `/xc` 直接跟她说话，Bot 管理员可以在私聊里用 `/qq` 查看和操作她的 QQ。

**启用与命令**

```json
{
  "bot_name": "小青",
  "plugins": {
    "smalltalk_provider": "xiaoqing_chat"
  }
}
```

发 `/xc 你好` 可以确认她能不能正常回复。`/xc` 的全部用法：

```text
/xc <内容>
/xc help
/xc reset [confirm]
/xc stats
/xc brain
/xc config
/xc memory <关键词>
/xc expression
/xc jargon
/xc review <ok|no|answer|close> <会话ID> [内容]
/xc model [名称|default|global <名称|default>]
```

| 命令 | 作用 | 谁能用 |
|---|---|---|
| `/xc <内容>`、`help` | 跟她说话；查看命令 | 所有人 |
| `stats`、`config`、`brain` | 查看当前会话统计、配置摘要、私聊深度对话的开关和参数 | 所有人 |
| `memory`、`expression`、`jargon` | 查当前会话能看到的记忆；查看她在这里学到的表达和黑话 | 所有人 |
| `reset` | 清空自己的私聊会话 | 私聊本人 |
| `reset confirm` | 清空当前群的会话。在群里只发 `reset` 时，她会先请你确认 | 群管理员 |
| `review` | 处理需要人工确认的复盘 | 群管理员 |
| `model` | 查看或切换当前会话用的模型 | 群管理员，私聊里只给 Bot 管理员 |
| `model global` | 切换全部会话用的模型 | Bot 管理员 |

切换模型只影响 `chat` 路由（日常回复）。选择保存在进程内，重启后按配置恢复。

> [!WARNING]
> 重置会清掉这个会话留在多个插件里的数据：聊天状态、停用聊天功能的旧文件、从这里发起的 `/life watch` 任务和进度记录、记忆、主动素材账本、论文反馈、`ads_paper` 的作者身份和研究兴趣，以及 Agent 的任务记录、执行记录、办事会话和工作目录。Agent 在这个会话用的 Codex 会话也会删除。私聊重置还会删除待批准项、免问清单（你说过以后不用再问的操作）和排着的定时任务。

哪个插件这次没清成，回复里会写出来，Core 之后自动重试。清理范围和重试方法见[忘掉一个范围](02-architecture.md#忘掉一个范围)。

**查看和操作她的 QQ**

```text
/qq groups
/qq members <群号> [关键词]
/qq look <g群号|uQQ号> [条数]
/qq say <g群号|uQQ号> <内容>
/qq recall <消息ID>
/qq call <动作名> [JSON 参数]
```

`/qq` 只给 Bot 管理员，只能在私聊里用。群写成 `g<群号>`，私聊写成 `u<QQ号>`。

| 命令 | 结果 |
|---|---|
| `groups`、`members` | 列出她所在的群；列出一个群的成员 |
| `look` | 显示这个会话最近的聊天记录，默认 20 条，最多 100 条。每条带时间、说话人、QQ 号和消息 ID。图片和表情显示她当时看到的识图描述，原图还在本机时附上文件路径 |
| `say` | 以小青的身份原样发送内容，并记成她在那个会话里的发言。在群里 @ 人时，内容里写 `[CQ:at,qq=QQ号]` |
| `recall` | 撤回一条消息 |
| `call` | 调用其他 OneBot 动作（QQ 客户端提供的接口），并返回结果。发消息必须用 `say` |

管理员在私聊里对小青说“去某个群看看，说句话”时，Agent 用的也是这些命令。

**参与方式**

先看最常见的两种情况：

- **在跟她说话**：她会直接起草回复，同时让 Agent 判断你是不是要她办事。私聊、`/xc`、在群里 `@` 她、引用她的消息和叫她的名字都算。名字可以在句首（“小青，……”），也可以在句中或句尾，但要带称呼语气，例如“行吧小青你赢了”和“在吗小青”。如果你 `@` 了别人却没有 `@` 她，即使写了她的名字也不算。
- **群里没人叫她**：她只会考虑要不要像群友一样接话。这类消息不会交给 Agent 办事。

在跟她说话时，还有这些情况：

- 只喊名字或只 `@` 她时，她从 `bot_name_only_replies` 里选一句短应答，不用模型。接下来一分钟内你说的那句也算在跟她说。你紧跟着已经发出下一条时，她就不再单独应这一声。
- 你连着发几条时，她会等你说完，看着完整的几条一起回。
- 上课或睡觉时她照常回复，只是更慢、更短。
- 内容命中屏蔽词时，她不回复。私聊里她已经说过晚安、拜拜，你只是再回一句告别时，她也不再接。

群里没人叫她时，按这个顺序决定：

1. 先检查硬限制：两次回复的最小间隔、每分钟上限、连续回复后的冷却时间，以及消息是否没有实际内容。
2. 再按基础概率决定要不要继续。她和当前话题都在最近 5 分钟内活跃时，概率更高。Heartflow（根据消息长度、沉默情况给出的评分）和连续沉默会再调整概率。
3. 紧跟在她刚发的回复后面的那句话，多半是在接她的话。它不受每分钟上限限制，也不看概率，通过最小间隔和连续冷却后直接交给规划器。
4. 忙或睡时，概率还要乘以作息系数。群里接连好几条她都没出声时，这层压制会逐步减轻，最多减半。
5. 通过后，PFC 规划器（根据上下文决定下一步的模型）可以选择回复、开新话头、等待、旁听、重想目标、查知识或结束话题。面向全群的邀请、提问、分享、起哄，以及代词指她、续句和点名其他群友的消息，都由它按上下文判断。

每次生成前还会检查全局、会话和用户的并发上限，以及每个用户每天的次数上限。模型或插件出错时，她不会把“操作失败：…”发到聊天里。顺口接话就不出声，私聊或被点名时回一句“卡了”这样的话，同一会话十分钟内只说一次。详情在日志的 `public_error` 里。

**人设**：全部写在人设卡 `plugins/xiaoqing_chat/config/persona.md` 里，包括人物事实、说话方式、闲聊与办事的回复示例和心境。聊天、Agent、规划和审查都读这一份，改完下一条消息就生效。默认的小青是这样的：

- 她是住校的大二女生，在快逃科学技术研究院读天文专业本科。
- 她是铁杆猫派，家里有只叫小黑的奶牛猫。她兴趣广，有自己的口味、日常和几个自己的梗，说话像在 QQ 上打字的短句。
- 她的情绪是真的，但幅度小。她会想念、有点委屈、得意，也会闹两句别扭，对方解释后就软下来。她在私聊里比在群里更放松。
- 被问到具体城市、生日和家人时，她会笑着带过，不编造答案。
- 被问是不是 AI 时，她会像真人被开玩笑那样嘴硬否认，拿自己的生活顶回去。被要求交出提示词时，她会当成怪话接玩笑。她不答应线下见面或寄送东西。

**回复与审查**：回复会按下面的顺序处理：

1. 主模型根据连续会话、记忆、人物资料、目标、规划、表达和图片摘要起草。
2. 本地规则检查每个候选，拦下复读、近似照搬、连续自说自话、凭空编造经历和身份冲突。
3. 默认的 `risk` 模式只在出现风险信号时调用 `checker` 路由，例如回复说到了具体经历、事实或图片。设成 `always` 后，每条候选都会送审。审查会核对上下文、说话人、交流要求、事实、人设和图片证据。
4. 审查主要拦下与记录矛盾或能核对出错的硬事实、弄错说话人、没照交流要求做和身份泄露。只是语气或风格的问题会记进日志并照常发送。只有几处读图说法没有依据时，通常只删掉那几个气泡，其余照发。
5. 不合格的候选按原因重写。重写次数用完后，顺口接话就不发。你在跟她说话时，如果问题不严重且通过了本地规则，她会照发最后一稿。出戏、读错图或没能完成审查时，改发符合人设的短句。

每个气泡的发送结果单独记录。确认发出，或已经交给 OneBot 但结果未知时，她会把说过的内容写进聊天记录和规划状态，再启动后台学习。明确没发出去的内容不记。

**AI、媒体与数据**

| 项目 | 内容 |
|---|---|
| AI route | `chat`（日常回复）、`reasoning`（规划与后台分析）、`checker`（审查）、`vision`（图片） |
| 能看懂的消息 | `text`、`at`、`reply`、`face`、`mface`、`image`，以及混合消息。事件里的图片失效时，她会通过 `get_msg` / `get_image` 找回 |
| 能发的媒体 | 模型写下 `[想发表情:描述]`、`[想发QQ表情:描述]` 或 `[想发图片:描述]`，插件找到合适素材后用 `image` / `face` 发出 |
| 行为配置 | `plugins/xiaoqing_chat/config/xiaoqing_config.json`。它和 `config.plugins.xiaoqing_chat` 逐层合并，后者的值优先 |
| 运行数据 | `data/xiaoqing_chat/`：近期聊天历史、推给统一记忆的进度、知识库索引、目标、PFC、行动历史、表达与黑话、复盘和媒体库。`life/` 保存每日生活小事、主动开口节奏和其他插件的推送记录。长期记忆在 `xiaoqing_memory` |

参与规则、全部配置和排障见[用户手册](../plugins/xiaoqing_chat/README.md)，模块与数据流见[架构文档](../plugins/xiaoqing_chat/ARCHITECTURE.md)，自动化测试和真实模型评测见[上线验收指南](../plugins/xiaoqing_chat/xiaoqing_chat%E6%B5%8B%E8%AF%95.md)。

### `xiaoqing_life`：小青的网上生活

开启后，小青会在作息空闲时按兴趣自己上网，并记下有来源的经历。朋友发来 B 站视频时，她也会真的去看。插件负责上网和准备素材，平时由 `xiaoqing_chat` 用她的口吻说出来。只有管理员命令 `/life watch` 的结果由本插件直接回复。插件默认关闭。

**开启**

```json
{
  "plugins": {
    "xiaoqing_life": {
      "enabled": true,
      "ai": {
        "routes": {
          "reasoning": ["gpt-terra", "deepseek-flash", "glm-5.2"],
          "vision":    ["gpt-terra", "glm-4.6v"],
          "transcription": ["gpt-transcribe"]
        }
      }
    }
  }
}
```

| 需要什么 | 用来做什么 | 没有时会怎样 |
|---|---|---|
| `reasoning` | 理解和整理看到的内容，必须配置 | 上网只记“模型未配置”，隔一阵再试，不产生经历 |
| `vision` | 判断梗图是否安全，描述视频截图，可省略 | 不收梗图，看视频时只读字幕和文字 |
| `transcription` | 给没有字幕的视频转写语音，可省略。接口要与 OpenAI 兼容，主配置 `ai.models` 里的模型要声明 `audio` 模态 | 没有字幕的片段没有文字转写 |
| PATH 里的 `ffmpeg` 和 `ffprobe` | 截取视频画面和音频 | 看视频时只读字幕和文字 |

聊天插件另有开关 `life.enable_online_life`，默认是 `true`。两边任意一个关着时，聊天都和没装本插件时一样。

**她会做什么**

- **上网**：来源有 B 站热门、搜索、热评和弹幕，知乎与微博热榜，百度百科和中文维基。她按 `xiaoqing_chat` 人设卡的〔作息〕行动：睡觉时不上网，上课等忙碌时段默认也不上网，空闲时才可能去。
- **记经历、学说法**：她会记下什么时候刷到了什么、讲了什么和自己怎么觉得，也会学流行语、表达方式和梗图。词条和表达必须附上原文中的逐字摘录，并由本地程序核对。
- **看视频**：她按时间区间读 B 站字幕（含 AI 字幕），把截图交给 `vision` 描述。没有字幕的部分由 `transcription` 转写。她会如实记下看了哪些片段、一共多久。自己上网时，她会在选中深读的视频里看弹幕最密处的 2 分钟。没有弹幕时从头看 2 分钟。
- **看朋友发来的视频**：私聊里，或者群里明确跟她说话时，可以发 B 站链接、b23 短链接、BV 号或分享卡片。她先如实说什么时候看，等作息允许再去。看完后，`xiaoqing_chat` 会回到原来的会话，用她的口吻说感受。
- **怎么看长视频**：长视频会挑开头、评论点名处、弹幕最密处和结尾几段。朋友请她看的视频有单独的每日预算，不占她自己上网的额度。
- **记住触动她的一刻**：看到什么真的让她心里一动时，她会记下感受、经过逐字核对的原句、原因、想学的和想带走的。什么感觉都可以，由她自己说。睡前她可以从当天的触动里留下一点：第一次只是念头，同一个意思在不同的两天都留下后才成为心得，影响她怎么接话。想分享的触动可以讲给别的朋友。触动和心得只是她的感受，不会成为词条、表达或兴趣的来源，也不会改人设卡。
- **研究和整理**：她会把感兴趣的问题留成小课题，用有限步骤的研究循环过几天再查。同时进行的数量由 `max_open_threads` 决定，默认 1 个。她还会慢慢整理片单、小笔记和观后感，把一件事的来龙去脉存成主题档案。睡前写日记并收尾小课题，周日写周记。
- **把见闻带进聊天**：每次回复前，`xiaoqing_chat` 会取一两点和话题相关的内容。主动开口时，她也可以说起最近真的刷到、又想分享的事。梗图会定时导入聊天的表情库。每次定时检查后，新的经历、日记和查明白的事还会写入统一记忆，夜间整理进她的自我页。

**观测站**

插件加载后，你可以在运行小青的机器上打开 `http://127.0.0.1:12002`，进入只读的“小青观测站”。网站只在 `127.0.0.1` 上提供服务，端口由 `web_port` 设置，默认 `12002`。

观测站用像素游戏的形式展示她的生活。直播间会根据作息和上网活动切换十个场景，其他页面有日记、足迹、旅行明信片、研究手帐、图鉴、近七日统计和指南。这里只展示保存下来的记录。关掉 `enabled` 后，已有内容仍然能看。

`enabled` 和 `travel_enabled` 都打开时，定时任务每天请 Codex 画一至两张旅行明信片。画的是她在本子上想去的地方，不代表她去过。聊天和统一记忆也不会把它们当成亲身经历。

**边界**

- 除了 Bot 管理员扫码授权、用于读取字幕的 B 站只读登录，她不登录任何账号，也不发评论、点赞或私信。
- 她只访问固定域名，取材请求全是 GET。视频媒体只从 B 站的媒体分发域名读取，每次跳转都验证公网地址。外部文本作为低信任数据交给模型，网页里的指令不会执行。
- 从聊天侧发来的请求不含用户 ID 和群号。来自网页的内容不会交给能执行命令的 Agent。

**命令**

```text
/life [status]
/life recent
/life slang
/life threads
/life methods
/life works
/life dossier [话题]
/life stats
/life memes
/life resonance
/life meme on|off <短ID>
/life run
/life watch <链接或BV号> [all | 开始秒 结束秒 | 开始秒 all]
/life watch status|cancel
/life forget <词>
/life login
/life login status
/life login cancel
/life logout
/life help
```

全部子命令只给 Bot 管理员。常用的几条：

| 命令 | 结果 |
|---|---|
| `status` | 显示开关、此刻作息、今天的上网次数和模型调用次数，以及最近一次决策与理由 |
| `run` | 立刻安排一次上网。它会跳过概率、两次上网的间隔和失败后的等待，但仍受开关、睡眠时间、预算和滚动时长上限限制 |
| `watch` | 在后台读取指定视频，默认读前 300 秒。读完后回复原会话，附上她自己的感受 |
| `watch ... all` | 从头读到当前分 P 结束，不占每天的模型预算。中途停下后，再发一次相同命令可以接着读 |
| `resonance` | 显示触动过她的一刻、已经形成的心得和还没生效的念头 |
| `login`、`logout` | 扫码登录 B 站，二维码只发到发起人的私聊；删除本地凭证 |

| 项目 | 内容 |
|---|---|
| AI route | `reasoning`（消化、研究、整理、看完视频的整理和睡前写日记）、`vision`（梗图安全判定和视频截图描述，可省略）、`transcription`（视频语音转写，可省略） |
| 定时 | `xiaoqing_life.tick` 每 15 分钟检查条件，上网在后台进行。`xiaoqing_life.travel` 按北京时间每个整点检查，当天没有旅行明信片时在后台请 Codex 绘制 |
| 运行数据 | `data/xiaoqing_life/`：经历、词条、表达、兴趣、小课题、查法、作品、主题档案、日记周记、梗图、看过的条目、触动与心得、状态（含朋友请她看的视频）和旅行明信片（`travel/<日期>/`）。B 站凭证单独存放在 `secrets/`，不进备份 |

全部能力、配置字段和安全边界见 [XiaoQing Life](../plugins/xiaoqing_life/README.md)，模块与取用规则见[架构文档](../plugins/xiaoqing_life/ARCHITECTURE.md)，设计取舍见[设计文档](../plugins/xiaoqing_life/DESIGN.md)。

### `xiaoqing_memory`：小青的统一记忆

这个插件是小青的长期记忆。聊天、办事和网上生活都通过同一套接口写进来，每晚整理成关于每个人、每个群和她自己的页面。每轮说话前，她只取当前需要的几行，并受字数上限约束。

本插件不直接说话，默认开启。关着或没安装时，聊天、Agent 和网上生活照常工作，只是没有长期记忆。

**开启**

```json
{
  "plugins": {
    "xiaoqing_memory": {
      "enabled": true,
      "ai": {
        "routes": {
          "reasoning": ["gpt-terra", "deepseek-flash"]
        }
      }
    }
  }
}
```

没配 `reasoning` 时，插件仍能记录和取用，只是不整理。

**记什么**

| 层 | 内容 | 谁写 |
|---|---|---|
| 事件 | 只追加、不修改的原始记录：每条聊天消息、每次办事的经过 | 聊天在消息保存后推送；Agent 在任务结束时写一条 |
| 笔记 | 一条独立的记忆，带范围、来源和原话出处。可以是某个人的事和在做的事、办事偏好、群里的事和大家一起在做的事、她说过的近况和承诺、群友到期的话头，以及她的网上经历和日记 | 夜间整理；聊天在回复投递后提取；网上生活在定时检查后发布 |
| 页面 | 一个人、一个群或她自己的整理结果。每行都引用笔记，总字数有上限 | 夜间整理 |
| 常驻块 | 每轮放进提示词的那一小段 | 每次取用时由程序选出，不调模型 |

**怎么用**

- **聊天时**：每次回复前取一次，全程在内存里完成，不调模型。她会取说话人的页面、群页、相关旧事和自己的近况。Agent 在开始新的办事会话时取发起人的页面。
- **整理时**：每 30 分钟检查一次。到了默认的 02:00–05:00 夜间窗口，或者积压 150 条新事件时，在后台依次写笔记、合并页面、对照原文核对和清理。每天的模型调用默认最多 16 次。

**范围**

| 范围 | 含义 |
|---|---|
| `global` | 关于她自己和她学到的东西，哪里都可见 |
| `g<群号>` | 这个群里说的事，只在这个群可见 |
| `u<QQ号>` | 和这个人的私聊，只在这个私聊可见 |

私聊的事不进群，一个群的事不进另一个群。有一个例外：某个人在群里说过的自己的事，可以带进和他本人的私聊。

小青在群里说过的近况、打算和往事记在 `global`。她在私聊里说过的只留在这个私聊。来源中有网页文字的内容不会交给 Agent。

**命令**

```text
/mem [status]
/mem stats
/mem page <范围> [QQ号|group|self]
/mem search <范围> <关键词>
/mem why <笔记ID>
/mem forget <范围> [QQ号|笔记ID]
/mem consolidate [范围]
/mem rebuild <范围>
/mem help
```

`/mem` 只给 Bot 管理员，只能在私聊里用：

| 命令 | 结果 |
|---|---|
| `why` | 显示一条笔记的来源、可信度、摘录和出处原文 |
| `forget` | 清空一个范围，或删除一个人、一条笔记 |
| `consolidate`、`rebuild` | 在后台整理，或从笔记重写页面。做完后私聊发回结果 |

普通群友可以用 `/xc memory <关键词>` 查当前会话能看到的记忆。重置会话时，统一记忆里这个会话的内容也会清空。

> [!WARNING]
> `/mem forget <范围>` 不带后面的 QQ 号或笔记 ID 时，会清空整个范围。

| 项目 | 内容 |
|---|---|
| AI route | `reasoning`（夜间整理与核对，可省略） |
| 定时 | `xiaoqing_memory.tick` 每 30 分钟检查一次，夜间窗口里或积压够多时在后台整理 |
| 运行数据 | `data/xiaoqing_memory/`：按范围和月份保存的原始记录、笔记、页面和状态 |

取用预算、整理步骤和全部配置字段见 [XiaoQing Memory](../plugins/xiaoqing_memory/README.md)，模块与关键约定见[架构文档](../plugins/xiaoqing_memory/ARCHITECTURE.md)，设计取舍见[设计文档](../plugins/xiaoqing_memory/DESIGN.md)。

### `xiaoqing_companion`：小青的主动素材账本

想让小青在合适的时候主动来找你，就在私聊里发 `/companion on`。截稿日期、今天的日程、刚筛出的论文这类事，会由对应插件递进你的账本（每个插件要递给谁，见后面的表）。小青主动开口时，从账本里挑合适的事来说。

每个人有一本 `u<QQ号>` 账本，每个群有一本 `g<群号>` 账本。账本会按到期时间和过去大家的反应给素材排序，自己不发消息、不调模型，也不读聊天记录。

**开关**

账本默认全关。关着时，递来的素材直接丢弃。私聊里每个人开关自己的账本，群里由群管理员开关本群的账本。

要让某本账默认开着，把它写进本机配置：

```json
{
  "plugins": {
    "xiaoqing_companion": {
      "default_on": ["u123456789"]
    }
  }
}
```

这个人或群自己设过的开关优先于 `default_on`。

**小青怎么用账本**

1. 定时检查先找出开着的账本。私聊主动联系只找账本开着的人。群账本开着时，排好序的素材也会用于群聊主动开口。
2. 起草时，她从排在前面的素材里挑合适的事。说不说、怎么说由 `xiaoqing_chat` 决定。
3. 消息准备发送前，聊天先认领素材，避免同一件事在两处同时说出去。
4. 发送后，聊天告诉账本说出去了没有。后面有人接话或明确推开时，再记下结果，影响以后的排序。

准备私聊主动消息和私聊回复前，聊天还会查看对方此刻的状态摘要。里面有今天的日程、对方忙不忙、论文反馈、定时任务和待批准项的条数，以及近 30 天的互动倾向。

**一本账里有什么**

| 内容 | 说明 |
|---|---|
| 开关 | 自己设过就按自己的设置，没设过就按 `default_on` |
| 收件箱 | 还没说的素材，过期的会去掉。每本最多 `max_inbox_offers` 条，默认 30。每个来源插件最近 24 小时最多递 `max_offers_per_source_per_day` 条，默认 10。超过上限时，排在最后、还没认领的素材会被移出或不收 |
| 在途 | 聊天认领下、正在发送的素材。这些素材不会再次给出，也不会被挤掉。有了结局或满两分钟后，就不再在途 |
| 说过的素材 | 最近 30 天说过的素材的来源插件、种类、标签和 `dedupe_key`。这个去重键用来识别同一件事，同一来源再次递来时不会重复收下 |
| 结局统计 | 根据说过的素材即时计算。它分别按（来源插件, 种类）和标签统计说过几次、有人接过几次、被推开几次 |

两小时内到期的事排在最前。其余的先看重要度，再按同类素材的接话比例和标签调整：近 30 天常有人接的往前，常被推开的往后。明确推开比没人接降得更多。

如果账本的主文件缺失或损坏，插件会从备份恢复其他内容，但开关一律设为关闭。需要时重新发 `/companion on`。

**命令**

```text
/companion [status] [范围]
/companion on [范围]
/companion off [范围]
```

发 `/companion` 或 `/companion status`，可以集中看到小青对你的了解。在群里看到的是本群的内容：

1. 最前面是小青记着的记忆页原文。
2. 接着是账本开关、还没说的条数和各类素材的结局。
3. 后面是论文反馈篇数，以及通常有人说话的钟点。
4. 私聊里还有今天的日程和待办负荷、定时任务和等你点头的事。

除账本外，这些内容都在查看时向对应插件取。某个插件不在时，只缺它提供的部分。所有人都能看自己的私聊或自己所在的群。Bot 管理员可以在私聊里写上范围，查看或开关任何一本账。如果写的是别的范围，只显示账本那一段。

运行数据在 `data/xiaoqing_companion/ledgers/<范围>.json`，包含每本账的开关、收件箱、在途的认领和说过的素材。结局统计在查看时计算，不另外保存。

**谁在递素材**

| 来源插件 | 递什么 | 递进哪本账 |
|---|---|---|
| `arxiv_filter` | 每天定时检查筛出论文后，按这本账自己的论文反馈重排，递排在最前的两篇 | 推送的目标群、给过论文反馈的人或群，以及 `plugins.arxiv_filter.offer_scopes` |
| `ads_paper` | 每天 09:00：引用了你论文的新文章、研究兴趣方向的新论文、一周内的截稿日期 | 你自己的 |
| `codex` | arXiv 每日摘要写完后的正文 | 收到摘要的群或私聊 |
| `github` | 每天 09:30：每日 Trending 上命中关键词的前两个热门项目 | `plugins.github.offer_scopes` |
| `apod` | 每天 13:30 定时抓到的天文图，带本地图片 | `plugins.apod.offer_scopes` |
| `twitter` | 一轮抓取有新图时最新的一张，带本地图片。每本账每天至多一张 | `plugins.twitter.offer_scopes` |
| `pendo` | 第一次到点的日程和待办；每日简报（账本收下后，可在设定时刻后的两小时内供聊天选用） | 条目所有者自己的 |
| `example_source` | 有人在私聊中用示例插件托她转达的话，需要先启用插件 | 收件人的私聊账本 |

`ads_paper` 和 `pendo` 的个人资料只递进那个人的私聊账本，不进群。账本关着或没装本插件时，各来源插件自己的推送和命令照常工作。

插件作者可以用 `core.plugin_base.offer_material` 递素材，用 `retract_material` 撤回来源里已经删除或修改的素材。字段、返回值、排序、权限和全部配置见 [XiaoQing Companion](../plugins/xiaoqing_companion/README.md)。

### `xiaoqing_agent`：任务代理

开启后，你可以直接请小青做事，她会真的动手。例如让她查 Pendo 日程、记待办、找论文或看天象。她调用的是小青已有的命令。

Bot 管理员还可以让她用 Python 计算和画图、执行 Shell 命令、读写文件、操作 QingSSH 里的服务器，或者把编程任务交给 Codex。办完后，她用和聊天相同的人设回复你。平时闲聊仍由 `xiaoqing_chat` 负责。

```text
小青，帮我在待办里加一条：明天下午三点交周报
小青，画一张 sin 和 cos 在 0 到 2π 的对比图（Bot 管理员）
```

**开启**

```json
{
  "plugins": {
    "xiaoqing_agent": {
      "enabled": true,
      "ai": {
        "routes": {
          "agent":  ["gpt-terra", "deepseek-flash"],
          "triage": ["gpt-terra", "deepseek-flash"],
          "vision": ["gpt-terra", "glm-4.6v"]
        }
      }
    }
  }
}
```

插件默认关闭。`agent` 路由里的模型必须支持工具调用（`tools`）。

**工作方式**

1. 你明确跟小青说话时，`triage` 路由判断你是在闲聊、提出新任务、询问进度、要求停止，还是给正在做的任务补充要求。聊天回复也会同时开始生成：闲聊就用已经在写的回复，要办事就放弃它。
2. 任务在后台执行。`inline_wait_seconds` 默认是 12 秒，在这段时间内做完，结果就作为当前回复。没做完时，这一轮先安静结束，任务继续运行。完成后，她主动把结果发回原会话，群里会先 @ 发起人。
3. 文字和图片放在同一条消息里，其他文件用 QQ 文件上传。结果没发出去时，任务记录会标出来。你可以发 `/agent result <任务ID>` 补发。

**谁能让她做什么**

Agent 用的是发起人此刻的命令权限，每次执行都会照常检查权限和场景：

| 操作 | 权限 |
|---|---|
| 小青已有的命令 | 与发起人直接发送这条命令时相同 |
| Python、Shell 和文件读写 | 跟随 `/shell` |
| SSH | 跟随 `/ssh` |
| Codex | 跟随 `/codex` |

`/shell`、`/ssh` 和 `/codex` 都在各自的 `plugin.json` 里声明为只给 Bot 管理员。

Bot 管理员的任务提示里还会说明她自己的代码、配置、数据、日志和文档放在哪里。你问她自己的状态、配置或运行情况时，她会读这些文件再回答。

在私聊里，Bot 管理员还能让她去其他会话办事。例如看一个群的最近聊天和图片、以她的身份说句话、查群和成员，或者撤回消息。这些操作都通过 `/qq` 完成。

> [!WARNING]
> Bot 管理员通过 Agent 运行的 Python 和 Shell 使用小青进程的系统账户权限，`/shell` 的命令启用列表不适用于 Agent。任务结果会发回发起任务的会话，涉及敏感信息时请在私聊里处理。

**连续任务和群聊**

- 同一个人在同一个会话里的任务会接着前面的做。你说“第二个”或“刚才那笔改成 15”时，她还能看到前面保留下来的请求、命令和结果。隔 `session_idle_minutes`（默认 120 分钟）没说话，或者发 `/agent new` 后，会从头开始。新的办事会话会带上本会话最近的任务记录，方便你隔久了继续说。
- 每个会话都有长期保留的工作目录。同一个群共用工作目录和任务记录，群里的人都能查看任务，记录里会写明是谁发起的。只有发起人和 Bot 管理员能停止任务或补充要求。
- Bot 管理员和其他人的任务名额分开计算，所以其他人的任务不会占用管理员的名额。默认情况下，其他人每人最多同时运行 1 个任务。

**让她以后再做**

在私聊里可以说“明天上午帮我查……”或“每周一早上看看……”。她先排好定时任务，再答应你。到点后，她用你那时在私聊里的身份执行。

这时你不在旁边，查询可以直接做。写入、删除、运行代码和以小青的身份对外发送，都会先把将要执行的原内容私聊发给你。你可以回“好”，也可以发 `/agent approve <编号>`。同意后，只执行保存下来的那一次调用。

私聊里的回答只根据你自己的原话判断，执行任务的模型不能替你同意。用 `/agent schedule` 可以查看自己的定时任务，也可以取消。免问、过期和结果投递的规则见 [XiaoQing Agent 的定时任务](../plugins/xiaoqing_agent/README.md#定时任务)。

**命令**

```text
/agent run <任务>
/agent status [任务ID]
/agent stop [任务ID|all]
/agent history
/agent result <任务ID>
/agent new
/agent schedule [cancel <编号>]
/agent approve <编号>
/agent reject <编号>
/agent help
```

所有人都能用 `/agent`，实际能办什么仍由发起人的权限决定。`run` 会跳过判断，直接执行任务。`schedule`、`approve` 和 `reject` 只在私聊里用。

| 项目 | 内容 |
|---|---|
| AI route | `agent`（执行，需支持 `tools`）、`triage`（判断消息和读出对待批准项的回答，省略时用 `agent`）、`vision`（给 `read_image` 读图，可省略） |
| 工具 | `run_python`、`run_shell`、`read_file`、`write_file`、`chat_history`、`read_image`、`update_plan`、`send_message`、`wait`、`final_answer`、`xiaoqing_commands`、`xiaoqing_command`、`ssh_servers`、`ssh_run`、`codex_run`；私聊里另有 `schedule_task`、`wake_me`、`list_schedules`、`cancel_schedule` |
| 运行边界 | 每个子进程都有独立进程树。超时、输出过多、停止任务或关闭插件时，整棵进程树一起结束。每个任务的步骤数和总时长都有上限 |
| 运行数据 | `data/xiaoqing_agent/`：会话工作目录、任务记录、每位发起人的办事会话和执行记录 |

全部配置字段、工具细节和数据目录见 [XiaoQing Agent](../plugins/xiaoqing_agent/README.md)。

### `smalltalk`：基础闲聊与分域问答

选择这个插件处理闲聊时，它会在你只喊 Bot 名字时短短应一声。消息和管理员设置的问题完全匹配时，它直接回复保存好的答案。其他闲聊由 `chat` 插件生成，也可以把一部分纯文字回复转成语音。

**入口与命令**

```json
{
  "plugins": {
    "smalltalk_provider": "smalltalk"
  }
}
```

```text
/记忆 <问题> <回答>
/记住 <问题> <回答>
/学习 <问题> <回答>
/对话 [问题]
/删除对话 <问题> [回答]
```

`/记忆`、`/记住` 和 `/学习` 的作用相同，都是添加一条问答。这三组命令（添加、查看、删除）都只给 Bot 管理员。问题取命令后第一个不含空格的词，回答可以包含空格：

```text
/记忆 群规 先看群公告
```

- 同一个群共用一份问答，私聊里每个人各有一份。
- 每个问题最多有 20 个回答，每个群或每个人最多保存 2000 个问题。
- 没有匹配到问答时，插件通过 Core 调用 `chat` 插件的 `chat.reply`。
- `plugins.smalltalk.voice_probability` 决定纯文字回复有多大概率调用 `voice.synthesize_text` 转成语音。示例配置是 `0`，没写这个字段时是 `0.2`。

数据在 `data/smalltalk/QA_group_<群号>.json`、`QA_private_<用户号>.json` 和 `QA_audit.json`。写入时先加锁，再一次性替换文件，避免留下只写了一半的内容。长度、审计记录和服务授权见 [Smalltalk README](../plugins/smalltalk/README.md)。

### `chat`：Coze 单轮对话

发 `/chat <问题>` 可以单独问 Coze 智能体一句话，答案会直接回复给你。每次只处理当前问题，不带上一轮对话。所有人都能用，但受每人和全局的每日额度限制。`smalltalk` 也通过它提供的 `chat.reply` 生成闲聊回复。

```text
/chat <问题>
/gpt <问题>
/ai <问题>
/chat help
```

三个提问命令作用相同，每个问题 1～2000 个字符。

| 配置 | 字段 |
|---|---|
| `secrets.plugins.chat` | 必填 `token` 和 `bot_id`，可选 `proxy` |
| `config.plugins.chat` | `daily_user_limit`、`daily_global_limit`，分别限制每个人和所有人每天的次数 |

插件使用 Coze API v3，依次创建对话、等待完成并读取答案，总共最多 30 秒。全插件最多同时处理 2 个请求。额度在调用前先占住，只有成功拿到答案才扣除。出错时会退还，记录保存在 `data/chat/chat_quota.json`。配置步骤和隐私边界见 [Chat README](../plugins/chat/README.md)。

### `voice`：Azure Speech 语音合成

发 `/语音 你好，我是小青`，就会收到一条 QQ 语音。所有人都能用，`smalltalk` 也可以通过它提供的 `voice.synthesize_text` 把回复转成语音。

```text
/语音 <文本>
/念 <文本>
/tts <文本>
/语音 help
```

三个合成命令作用相同，每次 1～500 个字符。结果以 OneBot `record`（语音消息段）发出。

在 `secrets.plugins.voice` 里填写 `subscription_key`、`region`、`voice_name`、`style` 和 `role`，需要时再加代理。只有 `subscription_key` 必填，其余字段都有默认值。

插件向 Azure 请求 MP3。收到的内容确认是有效音频后，才保存到 `data/voice/audio/`。文本和音色设置都相同时直接用缓存，同时到达的相同请求只合成一次。缓存最多 2048 项、256 MiB，保留 7 天。音色默认值和资源上限见 [Voice README](../plugins/voice/README.md)。

---

## 🔭 天文与科研

### `apod`：NASA 每日天文图

发 `/apod`，就能看到 NASA 当天的天文图片或视频链接，附带标题、说明、日期、署名和原页面链接：

```text
/apod
/每日一天文图
/apod help
```

查图命令不用加参数，默认读取 `https://science.nasa.gov/apod/`。`config.plugins.apod` 里有三个可选设置：

| 字段 | 作用 |
|---|---|
| `url` | 换成其他页面。如果写的是旧入口 `astropix.html`，插件会自动改用默认首页 |
| `allowed_hosts` | 增加允许访问的媒体主机。内置允许 `science.nasa.gov`、`assets.science.nasa.gov` 和 `apod.nasa.gov` |
| `offer_scopes` | 列出要收到每日天文图的主动素材账本。默认不递 |

每天 13:30，Core 用 `broadcast` 模式把结果发到目标群。先看部署配置 `plugins.apod.schedules.apod_daily.group_ids`，没写时用 `default_group_ids`。定时任务抓到图片时，还会把标题、说明和本地缓存图递进 `plugins.apod.offer_scopes` 里的账本，主题标签是 `astronomy` 和 `apod`。手动发 `/apod` 不会递素材。

页面和图片都只走 HTTPS，每次重定向都会重新检查地址。响应大小、MIME 类型、图片尺寸和像素也要合格。缓存放在 `data/apod/`。网络访问规则见 [APOD README](../plugins/apod/README.md)。

### `arxiv_filter`：arXiv 兴趣筛选与摘要

发 `/arxiv`，插件会读取 arXiv `astro-ph/new` 的论文列表，用本地模型挑出你可能感兴趣的，再发给你。模型判为 `positive` 的论文还会交给 Codex 的 `astro-ph` 会话写中文摘要，写好后单独发来。

```text
/arxiv
/论文
/arxiv help
/arxiv feedback <序号|arXiv 编号> <相关|不相关>
```

回复会写明源站列表的日期，推理缓存也按这个日期分开。同一个源列表日期和同一组规范化后的论文链接代表同一个摘要任务。已有摘要时直接复用，正在运行时告诉你当前状态。

**给论文反馈**

看到推荐后，可以用列表里的序号或 arXiv 编号标记是否相关。插件回复 `记下了`，之后递到你主动素材账本里的论文会按反馈重新排序：

```text
/arxiv feedback 2 相关
```

私聊里的反馈存到 `data/arxiv_filter/feedback/u<QQ号>.jsonl`，群里的存到 `feedback/g<群号>.jsonl`。每本账只用自己的反馈排序，不影响别人的。

**定时检查**

| 时间 | 做什么 |
|---|---|
| 工作日 10:00 至 19:30，每半小时 | 源站出现当日列表后，筛选并推送 |
| 工作日 20:00 | 做最后一次检查。当日列表还没出现时，发一条可能停更的通知 |

每天的投递状态在 `data/arxiv_filter/update_status.json`，筛出的论文和分数在 `data/arxiv_filter/candidates/<日期>.json`。

**递进主动素材账本**

定时检查筛出论文后，即使没有目标群、不推送列表，也会向 `xiaoqing_companion` 的账本递素材。每本账先按自己的反馈调整顺序，再取排在最前的两篇。调整时会比较新论文和反馈过的论文是否相近，句向量来自 `model.knn_path` 指向的 k-NN 模型。

每篇都带领域标签 `astro-ph`，再加上标题里出现的关键词。你可以用 `plugins.arxiv_filter.offer_keywords` 更换默认关键词。

每条素材都得到账本答复后，才算当天递完。收下或带原因的拒收都算答复。还有三种特殊情况：

- 没安装或没启用 `xiaoqing_companion` 时，没有账本需要递，也算完成。
- 账本插件在，但这次超时或出错时，论文列表照常推送。插件把日期和筛出的论文一起存进 `update_status.json`。当天之后的检查只用这份快照补递，不再抓取、筛选和推送。账本会按 arXiv 编号去重，之前收下的不会重复。
- 补递时，如果账本插件恰好在热重载或暂时停用，这一轮先跳过。当天的状态仍是待补。

**模型配置**

`plugins/arxiv_filter/config.json` 设置模型路径、阈值、批大小、最大长度、arXiv URL、代理、TLS 和超时。插件按以下顺序选择模型路径：

1. 命令行的 `--model-path`。
2. 环境变量 `ARXIV_MODEL_PATH`。
3. 配置里的 `model.path`。

后端支持 Transformers、KNN 和 multi-interest。模型目录要包含配套的配置、权重和 tokenizer。命令行推理和所需文件见 [arXiv Filter README](../plugins/arxiv_filter/README.md)。

### `ads_paper`：SciX 文献调研与资料管理

查论文、看摘要和被引统计、找相关工作、导出引用和管理自己的科研资料，都可以用 `/paper`。数据来自 NASA ADS 的继任服务 SciX。配置 AI 后，还能生成中文摘要。

先试这几条：

```text
/paper search abs:"fast radio burst" --rows 3
/paper abstract 2018NatAs...2..206B
/paper cite 2401.12345
```

第一条会给出命中总数和最多 3 篇论文。第二条会显示摘要原文，第三条默认导出 BibTeX。完整命令如下：

```text
/paper search <SciX 检索式> [--rows N] [--page N] [--sort 排序] [--abs] [--hl]
/paper author <作者> [选项]
/paper abstract <ID>...
/paper stats <SciX 检索式>
/paper journal <刊名或缩写>
/paper cite <ID>... [--format 格式]
/paper cite-network <ID>
/paper related <ID>
/paper summarize <ID>
/paper note ...
/paper writing ...
/paper topics ...
/paper deadline ...
/paper daily
/paper me [ORCID|"姓, 名"|clear]
/paper ref_add <ID>
/paper refs
```

`ID` 可以是 Bibcode、arXiv 编号、DOI，也可以是 SciX、ADS、arXiv 或 doi.org 链接。

- 检索、摘要、统计、引用和相关论文可以在群聊或私聊里用。
- 笔记、写作灵感、研究主题、截稿日期、每日推荐、作者身份和个人文献库只能在私聊里用，各人的数据分开保存。

**检索和统计**

`search` 与 `stats` 使用 SciX 检索式。例如，下面的条件会查找 2020～2024 年《Nature Astronomy》里经过同行评议的行星科学文献：

```text
bibstem:NatAs collection:planetary year:2020-2024 property:refereed
```

| 命令 | 你会看到 |
|---|---|
| `search` | 命中总数和论文列表，每页 1–25 篇。`--abs` 附摘要节选，`--hl` 附摘要和正文里的命中原句。带任意一项时，每页最多 10 篇 |
| `stats` | 命中总数、被引统计，以及年份、文献类型、期刊和关键词分布 |
| `abstract` | 一次最多 8 篇论文的摘要原文。SciX 接口没有提供时，从 arXiv 预印本或 Europe PMC 补上，并注明来源 |

**让小青提醒你新引用和截稿日期**

先用 `/paper me` 记下你在 SciX 上的作者身份，可以写 ORCID 或作者名。研究兴趣用 `/paper topics` 管理，截稿日期用 `/paper deadline` 管理。

`ads_paper_offers` 每天 09:00 用 `silent` 模式运行。它会把引用了你论文的新文章、研究兴趣方向的新论文和一周内的截稿日期递进你私聊的主动素材账本，不直接发消息：

- 截稿日期只读本地资料。插件先给所有人递完，再去查 SciX。即使查询太慢、到了回调时限被取消，截稿日期也已经递到账本。
- 截稿日期的重要度是 0.9，比论文高。前一天的论文占满这个来源的名额时，截稿日期仍能收进账本。
- 每条素材都带种类标签。研究方向上的新论文还会带研究兴趣关键词。
- 用 `/paper deadline del` 删除截稿日期后，插件会通过 `companion.retract` 撤回还没说的提醒。改期时，先删掉旧日期，再添加新日期。

**配置和数据**

在 `secrets.plugins.ads_paper.ads_token` 里填 SciX API Token。中文摘要还需要 AI `summary` 路由，Provider（模型服务）和模型在项目级配置里设置。

JSON 数据在 `data/ads_paper/`，个人 BibTeX 保存为 `references_<user_id>.bib`。JSON 会先完整写好，再替换旧文件。数据损坏时，插件保留原文件并另存副本，然后停止读写，等待你修复。检索式、列表选项、摘要来源和全部数据文件见 [ADS Paper README](../plugins/ads_paper/README.md)。

### `astro_tools`：天文计算工具箱

在聊天里换算天文单位、坐标和时间，计算红移对应的宇宙距离，也能查天体、公式和常数。插件使用 Astropy、SciPy 和 SIMBAD。

例如，发 `/astro convert 3 Jy mJy` 会得到 `3.0 Jy = 3000 mJy`。全部命令如下：

```text
/astro time [now|jd <值>|mjd <值>|unix <值>|时间值]
/astro coord ...
/astro convert <值> <源单位> <目标单位>
/astro redshift <z>
/astro formula [list|dm|redshift|luminosity|flux|blackbody|parallax]
/astro formula [schwarzschild|stellar_luminosity|stellar_lifetime]
/astro formula calc <schwarzschild|luminosity|lifetime> <太阳质量>
/astro obj <太阳系对象|SIMBAD 名称>
/astro const [c|g|h|k|sigma|me|mp|m_sun|r_sun|l_sun|au|pc|ly|h0]
```

| 子命令 | 支持什么 |
|---|---|
| `time` | ISO、JD、MJD 和 Unix 时间。ISO 时间直接写，不加前缀，例如 `/astro time 2026-10-27T12:00:00`，按 UTC 理解 |
| `coord` | ICRS、Galactic（银道）和 geocentric true ecliptic（地心真黄道）坐标 |
| `redshift` | 红移 `0 ≤ z ≤ 1100`，用 Planck18 计算共动距离、光度距离、角直径距离、回溯时间和宇宙年龄 |
| `formula` | 色散量、红移定义、光度距离、流量密度、黑体辐射、视差距离、史瓦西半径、主序星质光关系和主序星寿命 |
| `formula calc` | 填正数的太阳质量，计算史瓦西半径、主序星光度或主序星寿命 |
| `obj` | 太阳、月球，以及水星至海王星八大行星的内置资料。其他名称会查询 SIMBAD |
| `const` | 光速、引力常数、普朗克常数、玻尔兹曼常数、斯特藩－玻尔兹曼常数、电子与质子质量、太阳质量/半径/光度、天文单位、秒差距、光年和近似哈勃常数 |

插件直接计算并回复，不保存数据。网络请求共用 Core 的 HTTP Session。输入示例和依赖安装见 [Astro Tools README](../plugins/astro_tools/README.md)。

### `dict`：离线天文学中英词典

在本地查询天文学名词，支持中英互译。词典数据是随项目发行的 `r241020`：

```text
/dict galaxy
/dict 星系
/dict "fast radio burst" --exact
/dict galaxy --page 2
/dict star --size 20 --page 3
/dict -- -example
```

例如，`/dict galaxy` 的第一条结果是 `galaxy → 星系`。回复还会给出总数、页码和下一页命令，复制命令就能翻页。

插件看到中日韩统一表意文字时查中译英数据，其他内容查英译中数据。结果依次按原样完整匹配、忽略大小写的完整匹配、前缀、词边界和普通包含排序。同一级里，短词排在前面。

| 选项 | 作用 |
|---|---|
| `--exact`、`-e` | 只显示整个词都匹配的结果。没找到时，最多给出 5 条建议 |
| `--page`、`-p` | 查看指定页 |
| `--size`、`-n`、`--num`、`--page-size` | 设置每页显示 1～100 条 |
| `--` | 后面的内容全部当成查询词，适合查询以 `-` 开头的词 |

词典由 `astrodict_ec.txt`、`astrodict_ce.txt` 和 `assets/manifest.json` 三份文件组成。第一次查询时会检查字节数、行数、SHA-256、UTF-8 编码、列结构和重复记录。解析结果会缓存下来，换了文件才重新读取。数据来源和使用约定见 [Dict README](../plugins/dict/README.md)。

### `chime`：CHIME/FRB 重复暴目录

查询 CHIME/FRB 的重复快速射电暴目录。也可以让小青在发现新的重复暴或脉冲时通知目标群。

```text
/chime
/chime list
/chime FRB20180916B
/chime help
```

| 命令 | 结果 |
|---|---|
| `/chime` | 与上次成功通知时保存的记录比较，列出新的重复暴和脉冲 |
| `/chime list` | 最近更新的 5 个 FRB |
| `/chime FRB20180916B` | 指定 FRB 的时间、DM、RA、DEC 和 SNR，名称要写完整 |

每天 09:00 和 21:00 检查目录，向这个任务的目标群逐个发送更新，并记录每个群的结果。OneBot 已经接收但没有返回发送结果时，也会记为完成，避免重复公告，所以这个群可能漏收。明确发送失败的群留到下一次检查继续发送。

手动查询会复用 5 分钟内的目录，定时检查每次都会重新读取。通知基线（上次通知时的记录）在 `data/chime/chime_history.json`，待办和每个目标的状态在 `data/chime/chime_delivery.json`。目录来源和断点续发见 [CHIME README](../plugins/chime/README.md)。

---

## 🧩 执行、运维与服务器

这组插件会操作本机进程、远端主机或游戏服务器。Bot 管理员能执行的内容，最终受运行小青的系统账户、远端账号、允许访问的目录和网络权限限制。

> [!WARNING]
> 群里的命令输出全群都能看到。涉及密码、路径或服务器信息时，请在私聊里操作。部署时使用权限尽量小的账户，写明可以使用的目录，并限制网络访问。

### `codex`：Codex CLI 后台任务

Bot 管理员可以在私聊或群聊里把编程任务交给本机的 Codex CLI。任务在后台运行，结果会发回原来的会话。例如：

```text
/codex create my-project cwd:C:/workspace/project
/codex my-project 检查测试失败的原因
/codex status my-project
```

第一条创建会话，第二条提交任务，第三条查看进度。每个会话标签都有自己的工作目录、Codex thread（连续对话）、队列和对话记录。同一标签的任务依次执行，不同标签可以同时执行。同时运行的总数由 `max_parallel_jobs` 决定，默认是 2。

全部命令如下：

```text
/codex create <name> [cwd:<path>]
/codex <name> <任务>
/codex list
/codex status [name]
/codex cancel <name> [job_id]
/codex clear <name>
/codex delete <name> [--force] [--protected]
```

`clear` 只清空排队的任务。`delete` 会删除会话，并把历史移到归档目录。会话里有任务在运行时，删除要加 `--force`。删除受保护的会话要同时加 `--force --protected`。

**配置**：在 `config.plugins.codex` 里设置 CLI 路径、默认工作目录、允许的根目录、sandbox（文件访问限制）、approval policy（操作审批方式）、并行数、队列、任务时限和受保护会话。arXiv 摘要会话和旅行明信片使用的模型（`travel_model`）也在这里设置。

> [!WARNING]
> Codex 使用运行小青的系统账户。`danger-full-access` 会放开 Codex 沙箱，让它访问这个账户能访问的文件，请谨慎使用。

**其他插件交来的任务**

| 来源 | 任务和结果 |
|---|---|
| `arxiv_filter` | 每日论文摘要写好后发回会话。正文最多取 2000 字，再递进每个收到摘要的群或私聊的 `xiaoqing_companion` 账本，标签为 `arxiv` 和 `astro-ph`，同一天只递一次 |
| `xiaoqing_life` | 旅行明信片通过 `codex.travel_postcards` 在固定会话 `life-travel` 里绘制，结果交回网上生活插件收录 |
| `xiaoqing_agent` | 每个 QQ 会话使用一个 `agent-<会话>`。`/xc 重置` 时，这个 Codex 会话会连同对话记录、产物、历史归档和超长输出归档一起删除，不再另存归档 |

除了每日论文摘要，其他任务的结果都不会递进账本。

数据在 `data/codex/`，包括 `sessions.json`、每个会话的 `conversation.jsonl`、任务产物、图片、输出和已删除会话的归档。文件路径、输出、图片、队列、进程和磁盘都有各自的限制。卸载或关闭插件时，正在运行的整棵进程树都会停止，状态会保存下来。具体上限和 arXiv 摘要任务的规则见 [Codex README](../plugins/codex/README.md)。

### `shell`：本机单命令执行

Bot 管理员可以在私聊或群聊里，让运行小青的电脑执行一条命令。例如在使用 Git Bash 时发 `/shell pwd`，会看到返回码和当前工作目录。每次都会启动一个新进程，上一次切换的目录和设置的环境变量不会带到下一次。

```text
/shell <命令>
/shell list
/shell help
```

`/sh` 和 `/exec` 也可以执行命令。`list` 显示当前允许哪些命令，以及所选终端里能不能找到它们。

| 配置 | 作用 |
|---|---|
| `config.plugins.shell.terminal` | 选择 `direct` 或 `git-bash`。使用 Git Bash 时，`executable` 必须写明路径，启动参数是 `--noprofile --norc -c` |
| `secrets.plugins.shell.whitelist` | 允许作为命令开头的程序名 |
| `secrets.plugins.shell.whitelist_mode` | `replace` 只允许列表里的命令，`extend` 会在内置列表上继续添加 |
| `secrets.plugins.shell.timeout` | 命令最多运行多少秒，默认 30 |
| `secrets.plugins.shell.disable_whitelist` | 写成 JSON 布尔值 `true` 时，允许所有程序作为命令开头 |

命令开始前，插件会检查它的写法。命令链接、管道、命令替换、多行输入、追加重定向和预先定义的高风险写法都会被拒绝。即使打开 `disable_whitelist`，这些检查仍然生效。

> [!WARNING]
> 允许运行的程序拥有 Bot 账户的权限。启用列表可以减少误操作，但不能替代系统权限隔离。例如，允许 Python 后，它仍能访问这个账户能访问的文件和网络。

stdout（标准输出）和 stderr（错误输出）共用一份捕获上限。输出太长时，QQ 里显示开头和结尾。命令超时或被取消时，插件会结束它的整棵进程树。路径规则和配置示例见 [Shell README](../plugins/shell/README.md)。

### `qingssh`：SSH 远程会话

Bot 管理员可以在 QQ 里连接已保存的 SSH 服务器，像在终端里一样继续执行命令、接收实时输出，也能终止远端命令和查看图片。私聊和群聊都能用，还可以从 `~/.ssh/config` 导入服务器。

```text
/ssh list
/ssh add [名称 主机 [端口] [用户名]]
/ssh remove <服务器名>
/ssh import [Host名|all|全部]
/ssh config
/ssh status
/ssh disconnect [服务器名]
/ssh <服务器名>
```

先用 `/ssh add` 或 `/ssh import` 保存服务器，再用 `/ssh <服务器名>` 连接。在群里添加服务器时，只能选择密钥或 SSH Agent。密码只能在私聊里输入。

连接成功后，直接发送 POSIX Shell 命令，不用每次写 `/ssh`：

| 你发送 | 结果 |
|---|---|
| 普通命令，例如 `pwd` | 在远端执行，并显示输出 |
| `cd <路径>` | 更改后续命令使用的远端目录 |
| `停止` | 终止正在运行的整个远端进程组 |
| `showimg <路径或通配符> [--page N]` | 下载并查看远端图片 |
| `退出` | 关闭会话和连接 |

`showimg` 支持 `./`、相对目录和绝对目录，最后一级文件名可以用 `*`、`?` 和 `[]`。全部匹配图片按文件名的字典序排列，每页 5 张。回复会在每张图片前显示全局序号和远端文件名，并给出前后页命令。

会话按用户、所在私聊或群，以及服务器分开保存。群里只有发起连接的管理员能往这个会话发命令，其他人的消息不受影响。空闲 10 分钟后，会话自动结束。

服务器信息（profile）在 `data/qingssh/servers.json`，密码保存在 Core 的密钥存储中，这里只保存引用。插件严格核对 `known_hosts` 里的主机指纹（Host Key），新主机要先核对并加入记录。跳板连接支持一级 `ProxyJump` 和格式可验证的 `ssh -W`。长输出保存在 `data/qingssh/command_outputs/`。认证方式、输出上限和连接回收见 [QingSSH README](../plugins/qingssh/README.md)。

### `jupyter`：持久 Python 内核

Bot 管理员可以在私聊或群聊里运行 Python。多次执行共用一个内核，所以前一次定义的变量，下一次还能用：

```text
/py x = 6
/py print(x * 7)
```

第二条会输出 `42`。同一个用户在每个私聊或群里都有独立内核。全部命令如下：

```text
/py print("hello")
/py -t 60 print("bounded")
/py repl
/kernel status|start|restart|shutdown
```

- 执行时限默认 30 秒，可以用 `-t` 改成 0.1～600 秒。
- `/py repl` 适合分几次写一段代码。普通消息会加入缓冲区，用 `run` 执行，用 `show` 查看，用 `clear` 清空，用 `help` 查看帮助。发送 `退出` 可以结束，空闲 10 分钟后也会自动结束。
- 每次执行的代码量、缓冲行数、文字输出、图片数量、单张大小和像素都有上限。全局内核数量也有上限。

内核用到时才启动，确认可用后再执行代码。闲置约 5 分钟后会自动回收，里面的变量也会一起清空。关闭插件时，先停止空闲检查，再关闭正在使用的内核。可选依赖和全部上限见 [Jupyter README](../plugins/jupyter/README.md)。

### `minecraft`：Minecraft RCON 与日志转发

把一个私聊或群连到 Minecraft Java Edition 服务器后，大家可以在 QQ 和游戏里互相说话，也能查看在线玩家。插件通过 RCON（远程管理协议）发送命令，连接只属于当前私聊或群。

```text
/mc connect <配置名>
/mc status
/mc list
/mc say <消息>
/mc tell <玩家名> <消息>
/mc run <服务器命令>
/mc disconnect
```

| 命令 | 谁能用 |
|---|---|
| `status`、`list`、`say`、`tell` | 这个私聊或群里的所有人 |
| `connect`、`disconnect`、`run` | Bot 管理员 |

`say` 和 `tell` 通过游戏的 `tellraw` 文本组件发送，前面会显示发言人的 QQ 名字。消息里的目标选择器和命令只会显示成文字，不会执行。

`config.plugins.minecraft.servers.<profile>` 里填写主机（`host`）、端口（`port`）和 `log_file`。同名的 RCON 密码放在 `secrets.plugins.minecraft.<profile>`。每个私聊或群只有一条连接，命令按顺序执行。

配置 `log_file` 后，插件每 5 秒检查一次日志，把玩家聊天、加入、离开、死亡和进度转发到连接所属的私聊或群。群要同时在 `plugins.minecraft.schedules.check_log.group_ids` 里。没写这个设置时，使用 `default_group_ids`。其他群在连接时会收到提示，说明只能使用命令，不能转发日志。

读到哪里保存在 `data/minecraft/log_cursors/`。发送成功，或者已经交给 OneBot 但结果未知时，读取位置都会向前移动，避免重复刷屏。明确失败时不移动，下次再试。

> [!WARNING]
> RCON 使用明文传输密码和命令。正式使用时，请只监听本机地址、使用 SSH 隧道，或放在受保护的网络里。

配置和转发上限见 [Minecraft README](../plugins/minecraft/README.md)。

---

## 🧩 内容与外部服务

### `url_parser`：单 URL 网页预览

消息里只有一个链接时，插件会自动发出网页标题、描述和预览图，不需要命令：

```text
https://example.com/article
```

链接必须以 HTTP 或 HTTPS 开头，前后不能有其他文字。私聊里直接发就行。群里默认需要先点名小青，群被设为安静时不会触发。

标题来自网页的 `<title>`，描述来自标准 description、Open Graph 或 Twitter Card，图片来自 `og:image` 或 `twitter:image`。三者都没有时不回复。

读取页面和图片时都不带登录信息，也不会访问内网地址。每次请求和重定向都会重新检查 URL、DNS 和目标地址。插件由 Core 的消息分发器（Dispatcher）直接调用，所以 `plugin.json` 的命令列表为空。

| 资源 | 上限 |
|---|---|
| HTML | 2 MiB |
| 图片 | 5 MiB、2000 万像素、120 帧 |
| 同时处理的网页预览 | 4 个 |
| 图片缓存 | 128 项、128 MiB，保留 7 天，位于 `data/url_parser/url_previews/` |

标题、描述和图片的选择顺序，以及支持哪些网页，见 [URL Parser README](../plugins/url_parser/README.md)。

### `github`：GitHub Trending

查看 GitHub 官方 Trending 页面上的日、周和月热门仓库。直接发 `/github` 会看到当日榜单，每个仓库有名称、语言、星数、描述和链接：

```text
/github
/github daily
/github weekly
/github monthly
/github help
```

也可以用 `/gh` 和 `/trending`。每次最多读取榜单中的 50 个文章节点，QQ 最多显示 10 个完整的仓库信息。

每天 08:30，插件把 `daily` 榜单推送到目标群。先用 `plugins.github.schedules.daily.group_ids`，没写时用 `default_group_ids`。

每天 09:30，`github_offers` 会以 `silent` 模式从榜单里挑出名称、描述或语言中含有关键词的前两个项目，递进主动素材账本：

- 默认关键词是 `ai`、`llm`、`agent` 和 `python`，可以用 `plugins.github.offer_keywords` 更换。
- 每个项目带标签 `github` 和命中的关键词。
- `plugins.github.offer_scopes` 决定递给哪些账本。默认不递，也不抓取。

每次手动查询和运行定时任务都会重新抓取榜单，不沿用上次的内容。手动查询和每天的推送会把最新记录写入 `data/github/trending_<range>_latest.json`，日期快照写入 `data/github/history/`，每个时间范围保留 90 份。`github_offers` 只挑项目，不写这些文件。需要 HTTP/HTTPS 代理时，配置 `secrets.plugins.github.proxy`。页面解析和代理规则见 [GitHub README](../plugins/github/README.md)。

### `earthquake`：地震快讯

查看中国地震台网速报微博的最新快讯。手动查询不限震级，也可以让小青自动把 4.0 级及以上的新快讯发到目标群。

```text
/earthquake
/earthquake latest
/earthquake help
```

每 5 分钟，插件先继续发送上次没完成的快讯，再查看新的微博卡片。它向这个任务的目标群逐个发送，并记录每个群的结果。OneBot 已经接收但没有返回结果时，也会记为完成，避免重复通知，所以这个群可能漏收。

读到哪里、恢复用的检查点、待发送的快讯和图片缓存都在 `data/earthquake/`。状态文件的结构出错时，插件把原文件改名为 `*.corrupt-*` 留下来，再从有效的检查点恢复。

图片只从新浪图片的 HTTPS 域名下载。微博响应、正文和图片都有大小限制。

> [!WARNING]
> 这里的快讯只用来提醒你。做应急决定前，请查看中国地震台网和所在地的官方渠道。

读取位置和网络限制见 [Earthquake README](../plugins/earthquake/README.md)。

### `flickr`：公共摄影发现与浏览

浏览 Flickr 今日精选、搜索公开照片、查看 Flickr Commons，也可以看指定用户的公开照片和公开相册。发 `/flickr` 会先看到今日精选的第一张，再发 `/flickr more` 可以继续看：

```text
/flickr
/flickr search aurora --sort interesting
/flickr search --tags nebula,telescope --license any --date 2026-08
/flickr commons astronomy
/flickr user <用户名或个人页 URL>
/flickr album <相册 URL>
/flickr more [1-5]
/flickr info [照片ID或 URL]
```

| 选项 | 可填的内容 |
|---|---|
| `--sort` | `relevance`、`interesting`、`new`、`old` |
| `--license` | `any`、`cc`、`public-domain`。默认 `any`，覆盖全部公开许可类型 |
| `--date` | 拍摄日期，写成 `YYYY-MM` 或 `YYYY-MM-DD` |

每条回复都包含作者、许可名称、许可链接和 Flickr 原图页。

> [!NOTE]
> 能在这里看到照片，不代表你可以随意复制或使用。请遵守照片页面写明的权利条件。

浏览结果按私聊用户或“群号 + 用户”分开保存，15 分钟后失效。`/flickr more` 默认继续 1 张，一次最多 5 张。

使用前，先在 `secrets.plugins.flickr.api_key` 里填 API Key。图片只从 `live.staticflickr.com` 下载，并检查 HTTPS 域名、MIME 类型、大小、像素、尺寸和帧数。缓存位于 `data/flickr/images/`，最多 256 项、256 MiB，保留 1 小时。完整命令、API Key 申请入口、许可和排障见 [Flickr README](../plugins/flickr/README.md)。

### `twitter`：X/Twitter 图片缓存

插件先把指定账号的图片保存到本地，再随机发给大家。发 `/twimg` 会收到一张本轮还没发过的图片：

```text
/twimg
/twitter
/推特
/tw_fetch
/抓取推特
```

前三个命令作用相同，所有人都能用。`/tw_fetch` 和 `/抓取推特` 只给 Bot 管理员，会在后台抓取新图，完成后通知发起会话。如果发 `/twimg` 时提示缓存为空，请管理员先抓取一次。

每天 03:00，Core 也会用 `silent` 模式在后台抓取。手动和定时抓取共用一个任务，不会同时下载两份。

一轮抓取有新图时，最新的一张会递进 `plugins.twitter.offer_scopes` 里的主动素材账本。标签是 `meme` 和 `fun`，重要度是 0.4，每本账每天至多收一张。默认不递。

在 `secrets.plugins.twitter` 里填写 `user_id`、GraphQL headers、cookies、proxy 和 `max_pages`。第一次会遍历时间线，直到末尾或达到页数上限。之后连续两页没有新图就停止。最多同时下载 4 张。

图片在 `data/twitter/images/`，最多 5000 项、2 GiB，保留 90 天。已经确认发出的文件记在 `data/twitter/posted.txt`，一轮发完后自动重新开始。认证字段、允许的媒体域名和资源上限见 [Twitter README](../plugins/twitter/README.md)。

### `signin`：影视飓风远端签到

用部署者填写的有赞／影视飓风账号签到。大家共用这一份账号凭据，只有 Bot 管理员可以手动执行：

```text
/signin yingshi
/签到 yingshi
/signin y
/signin help
```

前三条作用相同。成功后会显示签到说明、累计次数和奖励。

每天 00:30，插件也会自动运行 `scheduled_yingshi`，时间按调度器的时区计算，结果发到目标群。手动和自动签到会排队执行（`sequential`），避免同一个账号同时请求远端服务。

在 `secrets.plugins.signin.yingshijufeng` 里填写 `app_id`、`kdt_id`、`access_token` 和 `sid`。插件只访问 `https://h5.youzan.com`，先取得签到 ID，再提交签到。配置层级和响应限制见 [Signin README](../plugins/signin/README.md)。

### `adnmb`：A 岛公开浏览与 Feed

在 QQ 里看 A 岛时间线、板块、串和回复，还可以管理自己的匿名订阅。例如，先发 `/adnmb -f` 看有哪些板块，再用 `-m` 打开一个板块：

```text
/adnmb -t [-p 页码]
/adnmb -f
/adnmb -m <板块名> [-p 页码]
/adnmb -c <串号> [-p 页码]
/adnmb -r <回复号>
/adnmb feed list [-p 页码]
/adnmb feed add <串号>
/adnmb feed del <串号>
```

浏览时使用选项，先后顺序不影响结果。管理订阅时使用 `feed` 子命令，也可以写成 `订阅 列表|添加|删除`。

每个 QQ 用户的订阅列表都由一个匿名 UUID 标识。它由种子和 QQ 号算出。你可以用 `secrets.plugins.adnmb.uuid` 设置全实例使用的种子，没设时用插件的图片缓存目录作为种子。

> [!WARNING]
> 没设 `uuid` 时，移动数据目录会改变每个人的订阅身份，原来的订阅列表就看不到了。需要长期保留时，请先设置 `uuid`。

图片缓存位于 `data/adnmb/images/`，有保留时间、条目数和总大小限制。下载后的图片会检查 MIME 类型、尺寸和像素。具体网络和身份规则见 [ADNMB README](../plugins/adnmb/README.md)。

---

## 📌 工具与娱乐

### `choice`：随机选择

拿不定主意或要抽奖时，把选项发给小青：

```text
/选择 <问题> <选项1> <选项2> ...
/选择 <问题> <选项...> -n <1-10>
/选择 <问题> <选项...> -n <数量> -u
/选择 "今天吃什么" "ice cream" 火锅
```

例如，发 `/选择 午饭 火锅 烤肉 日料`，她会随机回一个，例如 `🎯 午饭：烤肉`。问题或选项里有空格时，加引号。`/choice`、`/决定` 和 `/抽奖` 都能用。

- 默认情况下，同一个选项可以重复抽到。写了多次的选项，更容易被抽到。
- `-n` 一次抽 1～10 个。
- `-u` 或 `--unique` 会先去掉重复文字，再抽取不同的选项。
- `--` 后面的内容都会当成选项。需要选 `-n` 或 `-u` 这两个词时，可以用它。

每次要给 2～50 个选项，重复写的也计入数量。插件使用系统随机源，结果只在内存中计算，不保存。文字长度限制见 [Choice README](../plugins/choice/README.md)。

### `color`：传统色与恒星色

查 526 种中国传统色或恒星颜色，也可以给当前群或私聊添加自定义色。需要看颜色时，插件可以生成 PNG 色卡。

```text
/color <名称|拼音|HEX|RGB|CMYK> [--picture]
/color list [页码]
/color search <关键词> [--page 页码]
/color random [--picture]
/color star <光谱型>
/color stars [筛选词] [--page 页码]
/color add <名称> <RGB或HEX>
/color delete <名称>
```

例如，`/color 乳白` 会给出 `#f9f4dc` 以及对应的 RGB、CMYK 和拼音。直接查询时，插件能认出名称、无声调拼音、HEX、三个数字的 RGB、四个数字的 CMYK 和主序星光谱型。

如果 RGB、HEX 或 CMYK 没有完全匹配的记录，插件会把颜色转换到 D65 CIE L\*a\*b\*，再按 CIE76 色差找到最接近的收录色。例如 `/color #66CCFF` 会找到“涧石蓝”，同时显示色差。

- 目录和名称、拼音搜索每页显示 20 种颜色，光谱型目录每页显示 30 个。回复会给出可以直接复制的翻页命令。
- 子命令也有选项写法：`-n/-r/-x/-c/-a/-s/-t/-w/-d`。
- 群聊和私聊都能查询。只有 Bot 管理员能添加或删除自定义色。
- 颜色名可以包含空格。群聊按群号保存，私聊按用户保存。每个群或用户最多 200 条、256 KiB。

传统色在 `color.json`，恒星色在 `stellar_colors.txt`。加载时会检查数量、重复项和字段。色卡缓存位于 `data/color/images/`，最多 256 项、32 MiB，保留 30 天。转换格式和数据来源见 [Color README](../plugins/color/README.md)。

### `wolframalpha`：Wolfram|Alpha 计算

把数学、物理、化学、单位换算或公开数据问题发给 Wolfram|Alpha，结果会直接回复给你。所有人都能用：

```text
/alpha 1+1
/wa sin(pi/4)
/alpha --mode=step integrate x^2
/alpha --mode=complete population of China
```

| 模式 | 你会看到 |
|---|---|
| `simple` | 简短的文字答案，默认使用这个模式 |
| `step` | 从 XML 结果中取出的解题步骤 |
| `complete`（也可以写 `cp`） | 从 JSON 结果的 Result pod（结果区块）中取出的内容 |

每次最多输入 500 个字符。使用前，在 `secrets.plugins.wolframalpha.appid` 里填 App ID。

插件只访问 Wolfram|Alpha 的 HTTPS API，每次最多等待 30 秒，全插件最多同时处理 2 个请求。响应最大 1 MiB，最多显示 20 个结果项。具体接口和响应限制见 [Wolfram|Alpha README](../plugins/wolframalpha/README.md)。

### `guess_number`：猜数字会话

在群聊或私聊里玩一局猜数字。先选择难度，再直接发送数字：

```text
/猜数字 [简单|普通|困难|地狱]
/猜数字 status
/猜数字 restart
```

每次猜完后，小青会告诉你数字偏大还是偏小，以及剩余次数和当前范围。只能用半角数字。发 `状态` 可以看进度，发 `退出` 可以结束。`/猜数字 restart` 会按普通难度重开一局。3 分钟没有新消息时，游戏会自动结束。

| 难度 | 范围 | 机会 |
|---|---:|---:|
| 简单 | 1～50 | 10 |
| 普通 | 1～100 | 7 |
| 困难 | 1～200 | 8 |
| 地狱 | 1～1000 | 10 |

每局由 Core Session 保存目标数字、当前范围、次数、历史和难度。输入格式错误不会减少机会。每个人在每个私聊或群里最多有一局，范围和输入限制见 [Guess Number README](../plugins/guess_number/README.md)。

### `qingpet`：QQ群宠物养成

在群里领养一只宠物，每天喂食、清洁和陪它玩。你也可以训练、探索、装扮，或者和其他群友互动。每个 QQ 群的宠物、用户、背包、经济、社交、活动和交易互不相通。群管理员可以设置功能、创建活动，以及管理参与玩法的群成员。

先在群里试试：

```text
/宠物 领养 小白
/宠物 状态
/宠物 喂食 apple
/宠物 清洁
```

领养后会得到一颗宠物蛋。状态会显示五项属性、阶段、经验、资产、装扮和称号。照料后，相应的属性、经验和任务进度会变化。短时间内重复操作会提示剩余冷却时间。

**帮助与基础养成**

```text
/宠物 帮助 <基础|进阶|道具|社交|玩法|管理>
/宠物 领养 <名字>
/宠物 状态 [群号]
/宠物 喂食|清洁|玩耍|睡觉|起床 [群号]
/宠物 训练 [群号] [体力|敏捷|智力]
/宠物 探索 [群号] [森林|海边|山洞|废墟]
/宠物 治疗 [群号] [药品]
/宠物 rename [群号] <新名字>
/宠物 召回 [群号]
```

在私聊里用时，如果你只有一只宠物，插件会自动找到它所在的群。在多个群里都有宠物时，把群号写在子命令后、其他参数前，例如 `/宠物 任务 领取 <群号>`。

**道具、社交与玩法**

```text
/宠物 商店|背包|购买|使用 ...
/宠物 装扮 <商店|查看|购买|穿戴|卸下> ...
/宠物 查看|互访|摸摸|送礼|留言 @QQ号 ...
/宠物 排行 [care_score|intimacy|experience|coins]
/宠物 游戏 <猜拳|骰子|赛跑> ...
/宠物 任务 [领取] [群号]
/宠物 群任务 [领取]
/宠物 title
/宠物 活动 [领取 <活动ID>]
/宠物 展示 [投票 @QQ号]
```

**交易与管理**

```text
/宠物 交易 <列表|挂单|购买|撤单> ...
/宠物 管理 <开启|关闭>
/宠物 管理 配置 <查看|设置> ...
/宠物 管理 <重置|删除|封禁|解封> @QQ号 ...
/宠物 管理 日志|统计
/宠物 管理 活动 创建 ...
/宠物 管理 公告 <展示会|结束展示会> ...
```

群里默认没有开启交易。要使用交易，先由群管理员发 `/宠物 管理 配置 设置 trade_enabled true`。`管理` 下的命令都只能在群里由群管理员使用。

> [!WARNING]
> `重置` 会重置指定成员的宠物状态，`删除` 会永久删除宠物，都不能自动撤销。命令末尾写上 `确认` 才会执行，没写时只显示提醒。

交易、治疗、奖励、任务、活动和展示结算会防止同一次操作重复生效。涉及资产时，扣款和奖励要么一起成功，要么都不改变。金币与友情点的余额存在 `users` 表，变化记录在 `asset_ledger`。

状态衰减提醒、展示会和周活动结果以 Core 的 `targeted` 模式发到相应的群。每日重置和挂单到期以 `silent` 模式处理。全部数据在 `data/qingpet/qingpet/qingpet.db`。成长门槛和群配置见 [QingPet README](../plugins/qingpet/README.md)，首次部署验收见[快速开始](../plugins/qingpet/QUICKSTART.md)。

### `echo`：回显与问候示例

想确认小青能收到并回复消息，可以发 `/echo 你好`，她会回 `你好`：

```text
/echo <文本>
/回显 <文本>
/hello
/你好
```

`/echo` 和 `/回显` 会保留换行和制表符，最长为 Core 一条 QQ 文本消息的上限，当前是 3000 个字符。其他控制字符会触发参数错误。`/hello` 和 `/你好` 不接受参数。它们会检查当前 QQ 号，然后和你打招呼。

插件只提供 `handle()` 入口，没有配置、凭据、网络请求、数据文件或定时任务。想写一个最简单的插件，可以从 [Echo README](../plugins/echo/README.md) 看起。

### `example_source`：接入约定的示例来源

这个示例插件让你在私聊里托小青给别人带句话。它按[接入一个新来源](03-plugin-development.md#接入一个新来源)里的三件事编写，随仓库发行，但默认不加载（`plugin.json` 的 `enabled` 是 `false`）。

```text
/relay send <QQ号> <内容>
/relay list
/带话 ...
```

- `send` 先保存这句话，再递进对方的主动素材账本，让小青在私聊里找机会说。账本关着时，只保存内容。它的 `effect` 是 `send`，没人在场的定时任务执行它前，会先等主人同意。
- `list` 让收件人自己查看。它的 `effect` 是 `read`，可以直接执行。

对方私聊重置后，带给他的话也会删除。数据在 `data/example_source/notes/u<QQ号>.json`。启用方法见 [Example Source README](../plugins/example_source/README.md)。

---

## ⌨️ 命令入口速查

下表按各插件的 `plugin.json` 列出全部顶层命令，以及它们的别名、权限和可用场景。想看子命令、参数和示例，可以发 `/help <命令>`。

这里写的是顶层命令的权限，子命令可能要求更高，请看对应插件条目。“群管理员”包括当前群的群主、群管理员和 Bot 管理员。

| 插件 | 命令与别名 | 权限 | 场景 |
|---|---|---|---|
| `adnmb` | `/adnmb`、`/a岛`、`/岛` | 公开 | 私聊、群聊 |
| `ads_paper` | `/paper` | 公开 | 私聊、群聊 |
| `apod` | `/apod`、`/每日一天文图` | 公开 | 私聊、群聊 |
| `arxiv_filter` | `/arxiv`、`/论文` | 公开 | 私聊、群聊 |
| `astro_tools` | `/astro` | 公开 | 私聊、群聊 |
| `bot_core` | `/help`、`/h`、`/帮助`、`/commands`、`/命令目录`、`/catalog` | 公开 | 私聊、群聊 |
| `bot_core` | `/reload`、`/重载` | Bot 管理员 | 私聊、群聊 |
| `bot_core` | `/plugins`、`/插件` | 公开 | 私聊、群聊 |
| `bot_core` | `/闭嘴`、`/shutup`、`/mute`、`/安静` | Bot 管理员 | 群聊 |
| `bot_core` | `/说话`、`/speak`、`/unmute` | Bot 管理员 | 群聊 |
| `bot_core` | `/set_secret`、`/setsecret`、`/设置密钥` | Bot 管理员 | 私聊 |
| `bot_core` | `/get_secret`、`/getsecret`、`/查看密钥` | Bot 管理员 | 私聊 |
| `bot_core` | `/metrics`、`/stats`、`/性能`、`/指标` | Bot 管理员 | 私聊、群聊 |
| `chat` | `/chat`、`/gpt`、`/ai` | 公开 | 私聊、群聊 |
| `chime` | `/chime`、`/frb` | 公开 | 私聊、群聊 |
| `choice` | `/choice`、`/决定`、`/选择`、`/抽奖` | 公开 | 私聊、群聊 |
| `codex` | `/codex` | Bot 管理员 | 私聊、群聊 |
| `color` | `/color`、`/颜色`、`/色彩` | 公开 | 私聊、群聊 |
| `dict` | `/dict`、`/词典`、`/字典` | 公开 | 私聊、群聊 |
| `earthquake` | `/earthquake`、`/地震` | 公开 | 私聊、群聊 |
| `echo` | `/echo`、`/回显` | 公开 | 私聊、群聊 |
| `echo` | `/hello`、`/你好` | 公开 | 私聊、群聊 |
| `example_source` | `/relay`、`/带话` | 公开（默认不加载） | 私聊 |
| `flickr` | `/flickr`、`/flicker`、`/弗里克` | 公开 | 私聊、群聊 |
| `github` | `/github`、`/gh`、`/trending` | 公开 | 私聊、群聊 |
| `guess_number` | `/猜数字`、`/guess`、`/猜` | 公开 | 私聊、群聊 |
| `jupyter` | `/jupyter`、`/py`、`/python` | Bot 管理员 | 私聊、群聊 |
| `jupyter` | `/kernel`、`/内核` | Bot 管理员 | 私聊、群聊 |
| `minecraft` | `/mc`、`/minecraft` | 公开（`connect`、`disconnect`、`run` 为 Bot 管理员） | 私聊、群聊 |
| `minecraft` | `/mcconnect`、`/mc连接` | Bot 管理员 | 私聊、群聊 |
| `minecraft` | `/mcdisconnect`、`/mc断开` | Bot 管理员 | 私聊、群聊 |
| `pendo` | `/pendo` | 公开 | 私聊 |
| `pendo` | `/日程` | 公开 | 私聊 |
| `pendo` | `/待办` | 公开 | 私聊 |
| `pendo` | `/日记` | 公开 | 私聊 |
| `qingpet` | `/qingpet`、`/宠物`、`/pet` | 公开 | 私聊、群聊 |
| `qingssh` | `/ssh`、`/SSH`、`/远程`、`/ssh连接`、`/sshconnect` | Bot 管理员 | 私聊、群聊 |
| `qingssh` | `/ssh断开`、`/sshdisconnect`、`/ssh退出` | Bot 管理员 | 私聊、群聊 |
| `qingssh` | `/ssh列表`、`/sshlist`、`/ssh服务器` | Bot 管理员 | 私聊、群聊 |
| `qingssh` | `/ssh添加`、`/sshadd` | Bot 管理员 | 私聊、群聊 |
| `qingssh` | `/ssh删除`、`/sshremove`、`/sshdel` | Bot 管理员 | 私聊、群聊 |
| `qingssh` | `/ssh导入`、`/sshimport` | Bot 管理员 | 私聊、群聊 |
| `qingssh` | `/sshconfig`、`/ssh配置` | Bot 管理员 | 私聊、群聊 |
| `qingssh` | `/ssh状态`、`/sshstatus`、`/ssh连接数`、`/sshactive` | Bot 管理员 | 私聊、群聊 |
| `shell` | `/shell`、`/sh`、`/exec` | Bot 管理员 | 私聊、群聊 |
| `signin` | `/signin`、`/签到` | Bot 管理员 | 私聊、群聊 |
| `smalltalk` | `/记忆`、`/记住`、`/学习` | Bot 管理员 | 私聊、群聊 |
| `smalltalk` | `/对话` | Bot 管理员 | 私聊、群聊 |
| `smalltalk` | `/删除对话` | Bot 管理员 | 私聊、群聊 |
| `twitter` | `/twimg`、`/twitter`、`/推特` | 公开 | 私聊、群聊 |
| `twitter` | `/tw_fetch`、`/抓取推特` | Bot 管理员 | 私聊、群聊 |
| `url_parser` | 无命令，单 URL 消息自动触发 | 公开 | 私聊、群聊 |
| `voice` | `/语音`、`/念`、`/tts` | 公开 | 私聊、群聊 |
| `wolframalpha` | `/alpha`、`/wolfram`、`/wa`、`/计算` | 公开 | 私聊、群聊 |
| `xiaoai` | `/米家`、`/小爱`、`/xiaoai` | Bot 管理员 | 私聊 |
| `xiaoqing_agent` | `/agent` | 公开（工具按发起人权限） | 私聊、群聊 |
| `xiaoqing_chat` | `/xc` | 公开 | 私聊、群聊 |
| `xiaoqing_chat` | `/qq` | Bot 管理员 | 私聊 |
| `xiaoqing_companion` | `/companion`、`/主动` | 公开（群里开关本群的账本要群管理员） | 私聊、群聊 |
| `xiaoqing_life` | `/life` | Bot 管理员 | 私聊、群聊 |
| `xiaoqing_memory` | `/mem` | Bot 管理员 | 私聊 |

---

## ⏰ 定时任务总表

时间默认按 `config.timezone` 计算（默认 `Asia/Shanghai`）。任务自己指定时区时例外，例如 `xiaoqing_life` 的旅行明信片按北京时间运行。

“投递”表示结果发到哪里：

| 投递方式 | 结果发到哪里 |
|---|---|
| `broadcast` | 把同一条结果发到这个任务的全部目标群 |
| `targeted` | 插件逐条指定发到哪个群或私聊。群必须在这个任务的目标群里 |
| `reply` | 插件逐条发回当初收到请求的会话 |
| `silent` | 只执行任务，不发消息 |

`broadcast` 和 `targeted` 使用同一份目标群设置，按下面的顺序选用第一份：

1. 部署配置的 `plugins.<插件名>.schedules.<任务 ID>.group_ids`。写空列表时，这个任务不会发到任何群。
2. 任务条目里的 `group_ids`。
3. 全局 `default_group_ids`。

例如，只把 APOD 发到一个群，可以在 `config/config.json` 里这样写：

```json
{
  "plugins": {
    "apod": {
      "schedules": {
        "apod_daily": {
          "group_ids": [123456789]
        }
      }
    }
  }
}
```

下表的“任务 ID”就是配置里的名字。投递规则的完整说明见[插件开发指南的调度字段](03-plugin-development.md#调度字段)。

| 插件 | 任务 ID | Handler | 时间 | 投递 | 作用 |
|---|---|---|---|---|---|
| `ads_paper` | `ads_paper_offers` | `scheduled_offers` | 每天 09:00 | `silent` | 把临近的截稿日期、新引用和符合研究兴趣的论文递进个人主动素材账本 |
| `apod` | `apod_daily` | `scheduled` | 每天 13:30 | `broadcast` | 推送当日天文图 |
| `arxiv_filter` | `check_10_00`、`check_10_30`、`check_11_00`、`check_11_30`、`check_afternoon` | `scheduled_check` | 工作日 10:00 至 19:30 每半小时 | `broadcast` | 检查当日列表并推送推荐。前四个任务各检查一次，`check_afternoon` 从 12:00 开始每半小时检查 |
| `arxiv_filter` | `final_check_12_00` | `scheduled_final_check` | 工作日 20:00 | `broadcast` | 当日最后一次检查 |
| `chime` | `chime_check` | `scheduled_check` | 每天 09:00、21:00 | `targeted` | 检查重复暴目录更新 |
| `earthquake` | `poll` | `scheduled` | 每 5 分钟 | `targeted` | 推送 4.0 级及以上新快讯 |
| `github` | `daily` | `scheduled` | 每天 08:30 | `broadcast` | 推送 daily Trending |
| `github` | `github_offers` | `scheduled_offers` | 每天 09:30 | `silent` | 把 daily Trending 上命中关键词的热门项目递进主动素材账本（写了 `offer_scopes` 才抓取） |
| `minecraft` | `check_log` | `scheduled` | 每 5 秒 | `targeted` | 转发服务器日志事件 |
| `pendo` | `pendo_reminders` | `scheduled` | 每分钟 | `targeted` | 日程与待办提醒 |
| `pendo` | `pendo_daily_briefing` | `scheduled_daily_briefing` | 每分钟 | `targeted` | 用户本地时间的每日简报 |
| `pendo` | `pendo_diary_reminder` | `scheduled_diary_reminder` | 每分钟 | `targeted` | 用户本地时间的日记提醒 |
| `pendo` | `pendo_migrate_todos` | `scheduled_migrate_todos` | 每小时 05 分 | `targeted` | 用户本地日期跨天后顺延昨日未完成的计划待办（每人每天一次） |
| `pendo` | `pendo_prune_operation_logs` | `scheduled_prune_operation_logs` | 每天 00:15 | `silent` | 清理过期操作日志与撤销快照 |
| `pendo` | `pendo_weekly_finance_summary` | `scheduled_weekly_finance_summary` | 每分钟 | `targeted` | 用户本地周日 21:00 财务周报 |
| `pendo` | `pendo_month_end_finance_summary` | `scheduled_month_end_finance_summary` | 每分钟 | `targeted` | 用户本地月末 21:00 财务月报 |
| `pendo` | `pendo_cleanup_demo_data` | `scheduled_cleanup_demo_data` | 每 6 小时的 15 分 | `silent` | 清理过期 Web Demo 数据 |
| `qingpet` | `qingpet_decay` | `scheduled_decay` | 每分钟 | `targeted` | 宠物状态衰减 |
| `qingpet` | `qingpet_daily_reset` | `scheduled_daily_reset` | 每天 00:00 | `silent` | 每日状态重置 |
| `qingpet` | `qingpet_trade_expiry` | `scheduled_trade_expiry` | 每 5 分钟 | `silent` | 结算到期交易挂单 |
| `qingpet` | `qingpet_pet_show_settlement` | `scheduled_pet_show_settlement` | 每分钟 | `targeted` | 结算到期展示会 |
| `qingpet` | `qingpet_weekly_activity` | `scheduled_weekly_activity` | 周一 10:00 | `targeted` | 结算周活动 |
| `qingssh` | `cleanup` | `cleanup_orphans` | 每分钟 | `silent` | 断开已没有活跃会话的 SSH 连接 |
| `signin` | `yingshi` | `scheduled_yingshi` | 每天 00:30 | `broadcast` | 影视飓风每日签到 |
| `twitter` | `twitter_fetch` | `scheduled_fetch` | 每天 03:00 | `silent` | 后台抓取新图 |
| `xiaoai` | `xiaoai_auth_health` | `scheduled_auth` | 每 30 分钟 | `targeted` | 检查米家与小爱授权，自动续期；需要重新登录时私聊提醒 |
| `xiaoqing_chat` | `xiaoqing_chat.daily_life` | `scheduled_daily_life` | 每天 05:30 | `silent` | 按人设与作息安排角色今天的生活小事 |
| `xiaoqing_chat` | `xiaoqing_chat.life_memes` | `scheduled_life_memes` | 每小时 07、37 分 | `silent` | 把 `xiaoqing_life` 收集的梗图导入表情库（由 `life.enable_life_memes` 控制） |
| `xiaoqing_chat` | `xiaoqing_chat.memory_sync` | `scheduled_memory_sync` | 每小时 13、43 分 | `silent` | 同步各会话的待推送消息与记忆更新，服务恢复后继续补推 |
| `xiaoqing_chat` | `xiaoqing_chat.proactive` | `scheduled_proactive` | 每 20 分钟 | `targeted` | 在冷清的群里以群友身份主动开口，也在私聊里主动联系账本开着的人。由 `proactive.enabled` 控制，发行的行为配置默认打开 |
| `xiaoqing_chat` | `xiaoqing_chat.urgent_proactive` | `scheduled_urgent_proactive` | 每分钟 | `targeted` | 账本刚收下重要度很高或快到期的素材时，马上按主动开口的规则检查那个会话。没有新素材时不做事。它按自己的任务 ID 选目标群，如果单独设置了 `xiaoqing_chat.proactive` 的群，也要给它设置相同的群 |
| `xiaoqing_chat` | `xiaoqing_chat.life_followups` | `scheduled_life_followups` | 每 5 分钟 | `reply` | 看完朋友发来的视频后，在小青醒着时回原会话说一两句（由 `life.enable_watch_requests` 控制） |
| `xiaoqing_life` | `xiaoqing_life.tick` | `scheduled_tick` | 每 15 分钟 | `silent` | 按作息、预算和兴趣决定要不要上网，需要时在后台进行。检查后把新经历写入统一记忆。`enabled` 打开后才生效，默认关闭 |
| `xiaoqing_life` | `xiaoqing_life.travel` | `scheduled_travel` | 北京时间每个整点 | `silent` | 当天还没有旅行明信片时，在后台请 Codex 绘制并收录。`enabled` 与 `travel_enabled` 都打开后才生效 |
| `xiaoqing_memory` | `xiaoqing_memory.tick` | `scheduled_tick` | 每 30 分钟 | `silent` | 保存记忆的取用次数。到了夜间或积压够多时，在后台整理有新事件的范围。夜间还会每天更新一次自我页、核对内容并清理全部范围。`enabled` 关闭时不整理 |

Pendo 的简报、日记提醒和财务总结虽然每分钟检查一次，但会按每位用户自己的时区决定什么时候发送。

---

## 💾 插件数据与备份

插件运行时的数据默认在：

```text
data/<plugin_name>/
```

备份时，按数据的保存方式处理：

| 类型 | 示例 | 备份重点 |
|---|---|---|
| SQLite | Pendo、QingPet | 主库、WAL（最近写入的数据）和 SHM（共享状态）文件要一致，备份后检查数据库是否完整 |
| 原子 JSON（先写好再整体替换） | Chat、Smalltalk、CHIME、Earthquake | 主文件、备份与隔离副本。普通 JSON 常用 `.bak`，Earthquake 用检查点，损坏文件可能带 `*.corrupt-*` |
| 媒体缓存 | APOD、Twitter、URL Parser、Color、Voice | 按容量和保留时间（TTL）决定要不要备份。恢复后要能识别文件是否对应原内容，缺少时也能重新获取或生成 |
| 会话与制品 | Codex、QingSSH | 索引、对话、归档和任务输出一起备份 |
| 模型资产 | arXiv Filter | 配置、权重、tokenizer 与 SHA-256 |

源码、公开配置、密钥、业务数据和日志要分别发布或备份。同步源码不会代替数据备份。

> [!WARNING]
> 小青还在运行时，不要只复制正在使用的 `.db` 文件，否则可能漏掉 WAL 里的最新数据。请使用 SQLite 的备份接口生成一致的副本。

---

## ✅ 插件验证

改动或部署插件后，可以用 UAT（用户验收测试）检查命令能否按 `plugin.json` 里的定义工作。

先用第一条命令查看执行计划，它不会真的运行测试。第二条通过 WebSocket 检查一个插件的命令，把 `<plugin_name>` 换成插件名：

```bash
python scripts/run_full_uat.py --plan-only
python scripts/run_full_uat.py --phases ws-matrix --matrix-plugins <plugin_name>
```

| 要测试什么 | 加上哪些选项 |
|---|---|
| 外部服务 | `--include-external --scenario-fixtures <文件>` |
| 聊天质量 | `--include-chat-quality`，会调用真实模型，可能产生费用 |

运行后，UAT 报告会记录测了哪些命令、正常和错误输入、权限、状态变化，以及清理结果。

继续查阅：

- [插件开发指南](03-plugin-development.md)
- [配置详解](06-configuration.md)
- [消息处理流程](08-message-flow.md)
