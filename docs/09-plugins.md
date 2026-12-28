# 09 - 插件使用手册

中文 | [English](en/09-plugins.md)

想让小青做什么，就在这里找对应的插件。每个插件先说能帮你做什么，再给几条常用命令，最后说明谁能用、有什么限制。完整命令、全部设置和数据文件写在插件自己的 README 里，每一节末尾都有链接。

你的实例可能只加载了一部分插件。在聊天里发 `/plugins` 看本机加载了哪些，发 `/help <命令>` 看当前版本接受的用法和别名。

> [!TIP]
> 部署步骤见[快速开始](01-getting-started.md)。改设置前先看[生效矩阵](06-configuration.md#生效矩阵)。

---

## 使用帮助目录

忘了命令怎么写时，可以直接在聊天里逐层查：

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

`/plugins` 只列出当前进程已经加载的插件。插件的配置写在这三个地方：

| 配置 | 写在哪里 |
|---|---|
| 公开配置 | `config.plugins.<plugin_name>` |
| 密码、token 等凭据 | `secrets.plugins.<plugin_name>` |
| 各项任务使用的模型 | `config.ai.routes`，键是各插件共用的 `<route>` 或专属的 `<plugin_name>.<route>`，见[插件 route](06-configuration.md#插件-route) |

开头的 `config.` 和 `secrets.` 分别指 `config/config.json` 和 `config/secrets.json` 这两个文件。例如 `secrets.plugins.chat.token` 就是 `config/secrets.json` 里 `plugins` 下 `chat` 的 `token`。没写这两个前缀的 `plugins.<plugin_name>` 都在 `config/config.json` 里。

权限分三档，上一档能用的命令，下一档也都能用：

| 说法 | 谁能用 |
|---|---|
| 公开、所有人 | 能和小青聊天的所有人 |
| 群管理员 | 当前群的群主和群管理员 |
| Bot 管理员 | `config/secrets.json` 顶层或通道设置里 `admin_user_ids` 列出的账号，以及用 `/link` 和它们绑在一起的账号，见 [Bot Core 的使用条件](../plugins/bot_core/README.md#使用条件) |

---

## Core 与个人管理

### `xiaoai`：米家设备与小爱桥接

在私聊里用一句话查询或控制家里的米家设备。只有 Bot 管理员能用：

```text
/米家 查询 家里温湿度多少
/米家 关灯泡，开台灯
```

第一次使用要先装 `xiaoai` 扩展依赖、私聊扫码登录并选定音箱，步骤见米家插件说明的[使用条件](../plugins/xiaoai/README.md#使用条件)和[扫码登录](../plugins/xiaoai/README.md#扫码登录)。用自然语言控制还要在 `ai.routes` 里给 `xiaoai.plan` 指定模型，`设备`、`能力` 和结构化调用不需要模型。

**常用命令**

| 命令 | 结果 |
|---|---|
| `/米家 <原话>` | 按你的话查询或操作设备 |
| `/米家 查询 <原话>` | 只读取设备状态或天气，天气可以问未来 1 到 7 天。这句话需要改动设备时，整条请求不执行 |
| `/米家 设备` | 列出设备名称和在线状态，设备重名时同时显示编号 |
| `/米家 能力 <编号>` | 列出一台设备能查、能设置和能执行的功能，也可以写设备名 |
| `/米家 天气城市 北京` | 记住默认城市，之后查天气可以省略城市 |
| `/米家 份量 <编号> 10` | 记住喂食器每份约 10 克 |

插件会自动整理每台设备在 MIoT（米家的设备规格）里公开的属性、动作和事件。需要精确控制时可以用结构化调用。小青 Agent 也通过这些命令帮你查询和操作设备。只查询时她用 `/米家 查询`，定时任务到点、没人在场时也能直接执行；要改动设备时用 `/米家 <原话>`，没人在场时先等你点头。

**能做到哪一步**

- 温湿度直接读传感器，天气来自 Open-Meteo。
- 红外灯泡只支持开关。红外空调支持开关、模式、温度、风速和扫风。其中一部分（指定风速档位和扫风）由小爱音箱静默转发，回复会标明“待确认”。红外设备不回报状态，实际效果要到现场核对。
- 插件每 30 分钟检查一次授权并自动续期。需要重新登录时，小青会私聊提醒绑定的人。

> [!WARNING]
> 设备动作会影响真实的灯、空调和喂食器。一条请求包含多步操作时，中途失败后，已经完成的步骤不会撤销，看到“待确认”要先检查设备再重试。登录令牌以明文保存在 `data/xiaoai/token.json`。自然语言解析会把你的指令和设备信息（名称、房间、型号、在线状态）发给你配置的模型。

操作前的检查、喂食器规则和排障见[米家插件说明](../plugins/xiaoai/README.md)。

### `bot_core`：Core 管理入口

所有用户都可以用它查命令目录和已加载的插件，在私聊里绑定同一个人的多个账号。Bot 管理员还能给群静音、管理密钥和查看运行指标。

| 命令 | 场景与权限 | 功能 |
|---|---|---|
| `/help [查询] [page N]` | 公开 | 浏览或搜索命令目录，`/help json` 导出结构化目录 |
| `/plugins` | 公开 | 查看已加载的插件 |
| `/link` | 公开，限私聊 | 在主账号签发 10 分钟有效的认领码，在副账号发送 `/link <认领码>` 完成[绑定](06-configuration.md#绑定同一人的账号)。绑定后各账号共享主账号的全部权限 |
| `/link primary [账号]` | 公开，限私聊 | 副账号发送时自己成为主账号，主账号发送时写明换成哪个副账号。个人定时任务、提醒和主动消息以后发到新主账号 |
| `/unlink [账号]` | 公开，限私聊 | 解除当前账号的绑定，主账号写明账号时解除那个副账号。已合并的数据留在主账号 |
| `/闭嘴 [时长]`、`/说话` | Bot 管理员，群聊 | 暂停或恢复当前群的普通回复 |
| `/set_secret <路径> <值>` | Bot 管理员，私聊 | 更新 `secrets.json` 里已有的路径 |
| `/get_secret <路径>` | Bot 管理员，私聊 | 查看遮盖后的值，路径指向对象时列出键名 |

Bot 管理员还有查看运行指标和重启提示的命令，见 README。

- 绑定后，绑定的账号里只要有一个写在 `admin_user_ids` 里，各端都是 Bot 管理员。`/link` 和 `/unlink` 必须由本人发送，Agent 不能代办。
- `/闭嘴` 不写时长就是 10 分钟，也可以写 `30`（分钟）、`1.5h`、`2小时` 或 `30分钟`，最长 24 小时。静音期间，这个群里的普通聊天和链接预览都停下，命令、进行中的会话和只喊名字时的应答照常。静音只保存在内存里，重启后清除。
- `/set_secret` 只能修改已经存在的路径，写入后发布新版本的配置。`/get_secret` 不显示原值。
- 开启 `xiaoqing_agent` 后，Bot 管理员也可以在私聊里直接对小青说“把签到的 token 改成……”，她替你执行 `/set_secret`。办完后，她把这个值从自己的办事记录、聊天记录和记忆里换成 `〔已隐去〕`，配置路径照常保留；哪一处没隐掉，她在回复里告诉你。定时任务到点、没有人在场时，她不执行这条命令。

> [!WARNING]
> `/set_secret` 里的值会留在你和小青的聊天记录里，聊天记录可能泄露时，请更换这个凭据。绑定后各账号共享主账号的全部权限，包括管理员命令，账号丢失时请立即在主账号执行 `/unlink <账号>`。

别名、各命令的回复、密钥路径和值的写法见 [Bot Core README](../plugins/bot_core/README.md)。

### `pendo`：个人时间与信息管理

在聊天里记日程、待办、笔记、日记和账目，到点收到提醒，也能搜索、导入和导出。想集中整理时打开 Web 控制台，想在 iPhone 主屏看一眼时用 Scriptable 小组件，也可以把日程订阅到系统日历。所有人都能用，命令只在私聊里有效，每个用户的数据互相隔离。

发 `/pendo` 看有哪些模块，发 `/pendo help event` 看日程模块的命令，其他模块同理。`/日程`、`/待办`、`/日记` 分别是 `/pendo event`、`/pendo todo`、`/pendo diary` 的快捷写法，子命令和参数都相同，例如 `/待办 list today` 等于 `/pendo todo list today`。可以先试这几条：

```text
/pendo event add 明天9点组会，提前30分钟提醒
/pendo todo add 写周报 plan:2030-05-01 cat:工作 p:2
/pendo note add title:会议纪要 content 讨论部署方案 cat:工作 #复盘
/pendo diary add 今天完成了项目复盘 mood:happy score:8
/pendo ledger quick 35.5 午饭 cat:餐饮
/pendo search 组会 type=event range=last30d
/pendo web token
/pendo undo
```

成功后会回复记下的内容和 8 位的条目 ID，之后查看、修改和删除都用这个 ID。

- 日程分为单次、重复和多节点三种，重复日程一次最多生成 365 次。时间和已有日程重叠时，先说明冲突，回复 `yes` 才创建。
- 提醒发到主账号的私聊。没有确认时，每 5 分钟再提醒一次，最多再提醒 3 次。默认 23:00 到 07:00 是静默时间，普通提醒等到结束后再发，重要的条目照常提醒。用 `/pendo confirm <id>` 确认提醒。
- 删除和编辑可以在 5 分钟内用 `/pendo undo` 撤销。按集合删除日程，以及按分类删除待办和笔记，都没有二次确认，执行前先看一眼内容。
- 日记正文默认不会发给外部 AI。发送 `/pendo settings ai_consent on` 才允许。这个开关只管日记，日程等内容的自然语言解析可能用到你配置的外部 AI。
- 账本按整数分统计收入、支出和结余，金额以元（¥）显示。记账时没写 `cat:`，Pendo 沿用你同一收支方向、摘要完全相同的账目里用得最多的分类。没有这样的账目时，用 `guess:` 给的推测分类，也没写 `guess:` 就记为“其他”。
- 绑定了多个账号时，各个账号共用同一份数据，数据属于主账号。
- 到点的日程、待办和每日简报也会交给小青，她可能在私聊里主动提起。没有安装 `xiaoqing_companion` 时，提醒和简报照常发送。
- 在 Web 控制台里，一次性登录码 7 天内有效且只能用一次，登录后的浏览器会话保持 7 天。不要把登录码、Widget Token 和日历订阅链接交给别人，拿到它们的人可以读取你的日程。Token 泄露后，发送 `/pendo web widget-revoke` 吊销。
- 聊天里导出的 Markdown 只供阅读，不能导回。备份和迁移用 Web 控制台“数据迁移”页的 `.pendo.zip`，导入前先预览，已有同 ID 或同来源的记录不会被覆盖。
- iPhone 上的小组件和日历订阅怎么设置，见 [Scriptable 指南](pendo-scriptable-widget.md)。

全部命令、个人设置、数据文件和排障见 [Pendo README](../plugins/pendo/README.md)。

### `wechat_secretary`：个人微信工作秘书

替机主整理自己的微信来信。小青把归属和时间都明确的事项记进 Pendo，在 QQ 私聊里发来摘要和拟好的回复，由机主自己在微信发出。只有机主本人能用，默认关闭。

微信数据库在 Windows 电脑上，所以那台电脑要另外运行一个只读节点，经 SSH 把消息传给小青。两端怎么配置见 [README](../plugins/wechat_secretary/README.md#远端小青)。

| 命令 | 结果 |
|---|---|
| `/wx recent [会话]` | 列出最近活跃的会话，或查看一个会话最近的对话 |
| `/wx search <关键词> [@会话]` | 按正文搜索 |
| `/wx drafts` | 列出没办完的草稿和编号 |
| `/wx chats`、`/wx tier <会话> <all\|mention\|mute>` | 查看和设置哪些会话要分诊 |
| `/wx status` | 查看电脑是否连着、同步到哪里，还有多少草稿没处理 |
| `/wx run <编号>` | 批准草稿里的修改任务，由电脑上的 Codex 执行 |
| `/wx drop <编号>` | 忽略一份草稿 |
| `/wx help` | 显示全部命令和分诊档位说明 |

- 查资料、写草稿这类只读任务自动交给电脑上的 Codex，要改文件的任务等机主批准。每个任务只执行一次，超时或断线后请机主核对，不会自动重做。
- 私聊默认每条都看，群聊只看 @ 机主或所有人、以及引用机主的消息，公众号和系统号只归档。连着发的几句合成一张卡片。
- 本人在私聊里回复，或在群里引用那条来信回复后，对应的草稿自动作废。对方撤回来信时，已经记进 Pendo 的事项会提醒机主复核。

> [!WARNING]
> 两端的消息镜像都是明文。Codex 的只读沙箱不限制读取范围，允许它工作的目录请按 [README 的边界说明](../plugins/wechat_secretary/README.md#本机文件任务的边界)填写。

---

## 智能聊天与语音

小青这个角色由五个插件一起组成。你平时只需要和她聊天，其余四个在背后提供素材、记忆或办事能力：

| 插件 | 负责什么 |
|---|---|
| `xiaoqing_chat` | 和大家聊天，决定什么时候说、怎么说 |
| `xiaoqing_agent` | 有人请她做事时动手完成 |
| `xiaoqing_life` | 空闲时自己上网，留下见闻 |
| `xiaoqing_memory` | 记住人、群和她自己的事 |
| `xiaoqing_companion` | 替每个人、每个群记下各插件递来、可以主动说起的事，供聊天主动开口时选用 |

下面逐个说明怎么开启、怎么用和各自的边界。它们之间的分工、服务和数据归属见[系统架构的小青运行时](02-architecture.md#小青运行时)，每项服务和 capability（Core 签发给插件的能力）由谁使用见[声明式服务与 capability](03-plugin-development.md#声明式服务与-capability)。

### `xiaoqing_chat`：拟人聊天运行时

XiaoQing Chat 让小青像普通群友一样参与群聊和私聊。她会判断什么时候接话、接谁的话，看得懂图片和表情包，记得群友说过的事，也会学习本群的说法和黑话。发送前会在本地核对候选回复的依据，需要时由聊天模型修正一次。角色的名字由 `bot_name` 决定。

Core 把闲聊交给哪个插件处理，由 `smalltalk_provider` 决定。设成 `xiaoqing_chat` 后，普通聊天就由她接。你也可以用 `/xc` 直接跟她说话，Bot 管理员可以在私聊里用 `/channel` 查看和操作当前通道。

**启用与命令**

```json
{
  "bot_name": "小青",
  "plugins": {
    "smalltalk_provider": "xiaoqing_chat"
  }
}
```

发 `/xc 你好` 可以确认她能不能正常回复。最常用的命令：

| 命令 | 作用 | 谁能用 |
|---|---|---|
| `/xc <内容>` | 直接跟她说话，一定会得到回复 | 所有人 |
| `/xc stats` | 查看当前会话的统计 | 所有人 |
| `/xc memory <关键词>` | 查她记得的、当前会话能看到的内容 | 所有人 |
| `/xc model [名称]` | 查看或固定当前会话用的聊天模型 | 群管理员，私聊里只给 Bot 管理员 |
| `/xc model global <名称\|default>` | 固定或恢复全部会话用的聊天模型 | Bot 管理员 |
| `/xc reset` | 清空自己的私聊会话 | 私聊本人 |
| `/xc reset confirm` | 清空当前群的会话。在群里只发 `reset` 时，她会先请你确认 | 群管理员 |
| `/channel look <范围键> [条数]` | 看一个会话最近的聊天记录。`/channel` 还能列群和成员、以她的身份发言、撤回消息、调用通道动作 | Bot 管理员，只能在私聊里用 |

切换模型只影响 `chat` 路由（日常回复）。选择保存在进程内，重启后按配置恢复。管理员在私聊里对小青说“去某个群看看，说句话”时，Agent 用的也是 `/channel` 的命令。

> [!WARNING]
> 重置会清掉这个会话留在多个插件里的数据：聊天状态、从这里发起的 `/life watch` 任务和进度记录、记忆、主动素材账本、论文反馈、`ads_paper` 的作者身份和研究兴趣，以及 Agent 的任务记录、执行记录、办事会话和工作目录。Agent 在这个会话用的 Codex 会话也会删除。私聊重置还会删除待批准项、免问清单（你说过以后不用再问的操作）和排着的定时任务。

哪个插件这次没清成，回复里会写出来，Core 之后自动重试。清理范围和重试方法见[忘掉一个范围](02-architecture.md#忘掉一个范围)。

**参与方式**

- **在跟她说话**：私聊、`/xc`、在群里 `@` 她、引用她的消息或叫她的名字都算。她直接起草回复，同时让 Agent 判断你是不是要她办事。只喊名字或只 `@` 她时，她回一句预设的短应答，不调用模型。
- **群里没人叫她**：她像群友一样决定接不接，这类消息不交给 Agent。点名别人的消息留给对方；其余消息先过回复间隔和频率限制。她刚回过的那个人紧接着说的话算在接她的话，直接起草；别的按插话概率抽签，抽中后她仍可以选择不接，这一轮就不发。
- 模型或插件出错时，聊天里不出现 `操作失败：…`。私聊或被叫到时她回一句“卡了”之类的话，同一会话十分钟内只说一次；顺口接话时不出声。

细则见用户手册的[参与聊天的方式](../plugins/xiaoqing_chat/README.md#参与聊天的方式)和[普通群聊的参与条件](../plugins/xiaoqing_chat/README.md#普通群聊的参与条件)。

**人设**

默认人设写在人设卡 `core/persona.md` 里，顶层设置 `persona_file` 可以换成部署自己的卡片，聊天、Agent 和 Life 共用这张卡。默认的小青是住校的天文专业大二女生，像熟悉的群友那样用短句聊天；有人问她是不是 AI 时她会否认，也不答应见面或寄东西。完整设定见[人设](../plugins/xiaoqing_chat/README.md#人设)。

**必须知道的**

- 每条回复至少调用一次 `chat` 模型；数值类问题、后台学习和图片理解会额外调用 `reasoning` 和 `vision`，费用取决于你配置的路由。配了 `embedding` 路由时，她按语义从本群学到的说法里挑贴合这句话的几句：每句说法审核通过后算一次向量，每轮再为对方这句话算一条。
- 每个气泡的发送结果单独记录。确认发出，或已经交给通道但结果未知时，她会把说过的内容写进聊天记录，再启动后台学习。明确没发出去的内容不记。
- 草稿缺少依据时，模型根据具体原因修正一次。修正后仍缺乏依据时，被点名或在私聊中的小青可以告诉对方目前无法确认；普通群聊保持安静。
- `/channel` 的 `say` 和 `call` 会真的在通道里发消息、执行动作，只给 Bot 管理员。

参与规则、全部配置和排障见[用户手册](../plugins/xiaoqing_chat/README.md)。

### `xiaoqing_life`：小青的网上生活

开启后，小青会在作息空闲时按兴趣自己上网，并记下有来源的经历。朋友发来 B 站视频时，她也会真的去看。插件负责上网和准备素材，平时由 `xiaoqing_chat` 用她的口吻说出来。只有管理员命令 `/life watch` 的结果由本插件直接回复。插件默认关闭。

**开启**

```json
{
  "ai": {
    "routes": {
      "reasoning": ["gpt-terra", "deepseek-flash", "glm-5.2"],
      "vision": ["gpt-terra", "glm-4.6v"],
      "transcription": "openai/gpt-transcribe"
    }
  },
  "plugins": {
    "xiaoqing_life": {"enabled": true}
  }
}
```

路由写在顶层的 `ai.routes`，写法见[插件 route](06-configuration.md#插件-route)。`reasoning` 路由必须配置，没有时她不会上网，只记“模型未配置”。`vision`、`transcription` 路由和 PATH 里的 `ffmpeg`、`ffprobe` 可以省略：缺少时她不收梗图，看视频只读字幕和文字，没有字幕的部分没有语音转写。聊天插件另有开关 `life.enable_online_life`，默认是 `true`。两边任意一个关着时，聊天都和没装本插件时一样。

**她会做的事**

- **上网**：来源有 B 站热门、搜索、热评和弹幕，知乎与微博热榜，百度百科和中文维基。她按人设卡的〔作息〕行动：睡觉时不上网，上课等忙碌时段默认也不上网，空闲时才可能去。她手头的事（在读的书、在追的番）此刻的进展由聊天插件交来，上网时的感想、研究、作品和日记都看得到。
- **记经历、学说法**：她会记下什么时候刷到了什么、讲了什么和自己怎么觉得，也会学流行语、表达方式和梗图。词条和表达必须附上原文中的逐字摘录，并由本地程序核对。
- **看视频**：她按时间区间读 B 站字幕（含 AI 字幕），把截图交给 `vision` 描述，没有字幕的部分由 `transcription` 转写。她会如实记下看了哪些片段、一共多久。
- **看朋友发来的视频**：私聊里，或者群里明确跟她说话时，可以发 B 站链接、b23 短链接、BV 号或分享卡片。她先如实说什么时候看，等作息允许再去。看完后，`xiaoqing_chat` 会回到原会话，用她的口吻说感受。这类视频有单独的每日预算，不占她自己上网的额度。
- **记住触动她的一刻**：看到什么真的让她心里一动时，她会记下感受和经过逐字核对的原句。睡前她可以从当天的触动里留下一点，同一个意思在不同的两天都留下后才成为心得，影响她怎么接话。触动和心得只是她的感受，不会成为词条、表达或兴趣的来源，也不会改人设卡。
- **研究和整理**：她会把感兴趣的问题留成小课题，用有限步骤的研究过几天再查，也会慢慢整理片单、小笔记和观后感。睡前把这一天身上发生的事（聊天插件安排的生活小事）和网上看到的写成日记，没上网的日子也写；同时收尾小课题，周日写周记。前一天的日记没写成时，第二天补一次。
- **把见闻带进聊天**：每次回复前，`xiaoqing_chat` 会取一两点和话题相关的内容。主动开口时，她也可以说起最近真的刷到、又想分享的事。梗图会定时导入聊天的表情库。每次定时检查后，新的经历、日记和查明白的事还会写入统一记忆，夜间整理进她的自我页。

**观测站**

在 `config.json` 里写好 `plugins.xiaoqing_life.web_port` 后，可以在运行小青的机器上打开这个端口，进入只读的“小青观测站”，示例配置下是 `http://127.0.0.1:12002`。网站公开、不用登录，默认只允许本机访问。

观测站用像素游戏的形式展示她的生活：直播间会根据作息和上网活动切换场景，其他页面有日记、足迹、旅行明信片、研究手帐、图鉴、生活统计和指南。这里只展示保存下来的记录。关掉 `enabled` 后，已有内容仍然能看。

`enabled` 和 `travel_enabled` 都打开时，每天会请 Codex 画一至两张旅行明信片，需要能生成图片的 Codex CLI。画的是她在本子上想去的地方，不代表她去过。聊天和统一记忆也不会把它们当成亲身经历。

**命令**

```text
/life status
/life run
/life watch https://www.bilibili.com/video/BV1Poyaz8Ep4/
/life watch BV1Poyaz8Ep4 all
/life watch status
/life resonance
/life login
/life help
```

全部子命令只给 Bot 管理员。常用的几条：

- `status`：显示开关、此刻作息、今天的上网次数和模型调用次数，以及最近一次决策与理由。
- `run`：立刻安排一次上网。它会跳过概率、两次上网的间隔和失败后的等待，但仍受开关、睡眠时间、预算和滚动时长上限限制。
- `watch`：在后台读取指定视频，默认读前 300 秒，读完后回复原会话，附上她自己的感受。加 `all` 从头读到当前分 P 结束，中途停下后再发一次相同命令可以接着读。
- `login`：扫码登录 B 站，二维码只发到发起人的私聊，登录后她点开视频能读到更多字幕。

**费用和限制**

- 她自己上网、研究、整理和睡前写日记共用每天的模型调用预算，默认 60 次。朋友请她看的视频另有预算，默认每天开看 5 个、最多 65 次调用。
- `/life watch … all` 不占任何一份每日预算，一个两小时的视频约要 100–170 次模型调用，会产生相应的模型费用。
- 读取视频期间，她不能自己上网，睡前日记也要等视频读完。因此错过的那一天，日记在第二天补写。

**边界**

- 除了 Bot 管理员扫码授权、用于读取字幕的 B 站只读登录，她不登录任何账号，也不发评论、点赞或私信。
- 她只访问固定域名，取材请求全是 GET。视频媒体只从 B 站的媒体分发域名读取，每次跳转都验证公网地址。外部文本作为低信任数据交给模型，网页里的指令不会执行。
- 从聊天侧发来的请求不含用户 ID 和群号。来自网页的内容不会交给能执行命令的 Agent。

全部能力、配置字段、数据文件和排障见 [XiaoQing Life](../plugins/xiaoqing_life/README.md)。

### `xiaoqing_memory`：小青的统一记忆

这个插件是小青的长期记忆。聊天、办事和网上生活都通过同一套接口写进来，每晚整理成关于每个人、每个群和她自己的页面。每轮说话前，她只取当前需要的几行，并受字数上限约束。

本插件不直接说话，默认开启。关着或没安装时，聊天、Agent 和网上生活照常工作，只是没有长期记忆。

**开启**

```json
{
  "ai": {
    "routes": {"reasoning": ["gpt-terra", "deepseek-flash", "glm-5.2"]}
  },
  "plugins": {
    "xiaoqing_memory": {"enabled": true}
  }
}
```

路由写在顶层的 `ai.routes`，写法见[插件 route](06-configuration.md#插件-route)。没配 `reasoning` 时，插件仍能记录和取用，只是不整理。夜间整理要调用模型，每天默认最多 16 次。

**记录的内容**

记忆分事件、笔记、页面和常驻块四层：聊天消息和她真正办了事的经过记成事件，每晚整理成笔记和关于每个人、每个群和她自己的页面，每轮再从中取一小段常驻块放进提示词。各层由谁写入见 [XiaoQing Memory 的记录的内容](../plugins/xiaoqing_memory/README.md#记录的内容)。

**使用时机**

- **聊天时**：每次回复前取一次，不调模型。她会取说话人的页面、他提过而日子还没到的事、群页、相关旧事和自己的近况，群里还会取这段对话里另外几个人的简短页面，私聊里还会附上 Pendo 的当前安排。Agent 在开始新的办事会话时取发起人的页面。
- **整理时**：每 30 分钟检查一次。到了默认的 02:00–05:00 夜间窗口，或者积压 150 条新事件时，在后台依次写笔记、合并页面、对照原文核对和清理。

**范围**

| 范围 | 含义 |
|---|---|
| `global` | 关于她自己和她学到的东西，哪里都可见 |
| `g-2-qq-gq2tm` | 这个群里说的事，只在这个群可见 |
| `u-2-qq-gezdg` | 和这个人的私聊，只在这个私聊可见 |

私聊的事不进群，一个群的事不进另一个群。有一个例外：某个人在群里亲口说过的自己的事，可以带进和他本人的私聊。绑定了多个账号的人，私聊按主账号算。

小青在群里说过的近况、打算和往事记在 `global`。她在私聊里说过的只留在这个私聊。来源中有网页文字的内容不会交给 Agent。

**命令**

```text
/mem status
/mem stats
/mem page u-2-qq-gezdg self
/mem search g-2-qq-gq2tm 面试
/mem why n1a2b3c4d
/mem consolidate
/mem rebuild g-2-qq-gq2tm
/mem forget g-2-qq-gq2tm qq:123456789
```

`/mem` 只给 Bot 管理员，只能在私聊里用。`consolidate` 和 `rebuild` 在后台整理，做完后私聊发回结果，不受每天的模型调用次数限制。`forget` 清空一个范围，或删除一个人、一条笔记。

普通群友可以用 `/xc memory <关键词>` 查当前会话能看到的记忆。重置会话时，统一记忆里这个会话的内容也会清空。

> [!WARNING]
> `/mem forget <范围>` 不带后面的账号地址或笔记 ID 时，会清空整个范围，没有第二步确认，也不会删除原始聊天记录。

全部命令、整理步骤、取用预算和配置字段见 [XiaoQing Memory](../plugins/xiaoqing_memory/README.md)。

### `xiaoqing_companion`：小青的主动素材账本

想让小青在合适的时候主动来找你，就在私聊里发 `/companion on`。截稿日期、今天的日程、刚筛出的论文这类事，会由对应插件递进你的账本。小青主动开口时，从账本里挑合适的事来说。

每个人有一本 `u-2-qq-gezdg` 账本，每个群有一本 `g-2-qq-gq2tm` 账本。账本按到期时间和过去大家的反应给素材排序，自己不发消息、不调模型，也不读聊天记录。

**开关**

账本默认全关，关着时递来的素材直接丢弃。私聊里每个人开关自己的账本，群里由群主、群管理员或 Bot 管理员开关本群的账本。你绑定了副账号时，账本归主账号。

要让某本账默认开着，把它的范围写进本机配置：

```json
{
  "plugins": {
    "xiaoqing_companion": {
      "default_on": ["u-2-qq-gezdgnbvgy3tqoi"]
    }
  }
}
```

这个人或群自己设过的开关优先于 `default_on`。

> [!NOTE]
> 打开自己的账本，也表示聊天插件可以在私聊里主动联系你。说不说、什么时候说由 `xiaoqing_chat` 决定。

**小青使用账本的过程**

1. 定时检查先找出开着的账本。私聊主动联系只找账本开着的人，群账本开着时，排好序的素材也会用于群聊主动开口。
2. 两小时内到期的事排在最前，其余按重要度和近 30 天大家对同类素材的反应排序。起草时她从排在前面的素材里挑合适的事，说不说、怎么说由聊天决定。
3. 消息准备发送前，聊天先认领素材，避免同一件事在两处同时说出去。确认送达后向账本报告已说出，发送失败或结果未知时释放认领。

**常用命令**

```text
/companion on
/companion off
/companion status
/companion on g-2-qq-gq2tm
/companion web
```

`status` 集中显示她对你（群里是本群）的了解：记忆页、账本、论文反馈和通常有人说话的钟点，私聊里还有今天的日程、定时任务和等你点头的事。Bot 管理员在私聊里可以在 `on`、`off` 后面写范围，开关任何一本账，如第四行。`web` 在私聊里发给你网页登录码。

**“小青”页**

私聊发 `/companion web` 会收到一次性登录码和网页地址，登录码 7 天内可以用一次，登录保持 7 天。登录后可以看自己的 Agent 任务，同意或不要等你点头的事，删除定时任务，开关账本，看小青记着的关于你的那一页记忆。页面只显示你自己的内容。Pendo 网页侧栏的工作区里也有“小青”，在 Pendo 里直接打开。没有安装或没有开启 `xiaoqing_agent`、`xiaoqing_memory` 时，对应的那一块显示不可用。

**谁在递素材和限制**

- 目前递素材的有 `arxiv_filter`（每天筛出的论文）、`ads_paper`（新引用、新论文、截稿日期）、`codex`（arXiv 每日摘要）、`pendo`（到点的日程和待办、每日简报）、`xiaoqing_agent`（定时任务的结果）、`github`、`apod`、`twitter` 和 `example_source`。`github`、`apod` 和 `twitter` 要在各自的 `offer_scopes` 里列出账本才会递。
- 默认每本账最多留 30 条还没说的素材，同一个来源 24 小时内最多递 10 条，30 天内说过的同一件事不会重复收下。
- 账本关着或没装本插件时，各来源插件自己的推送和命令照常工作。

字段、返回值、排序、服务和调用方，以及全部配置见 [XiaoQing Companion](../plugins/xiaoqing_companion/README.md)。

### `xiaoqing_agent`：任务代理

开启后，你可以直接请小青做事，她会真的动手。例如让她查 Pendo 日程、记待办、找论文或看天象，办完后用和聊天相同的人设告诉你结果。她用的是小青已有的命令，平时闲聊仍由 `xiaoqing_chat` 负责。

Bot 管理员还可以让她用 Python 计算和画图、执行 Shell 命令、读写文件、操作 QingSSH 里的服务器，或者把编程任务交给 Codex。

**开启**

```json
{
  "ai": {
    "routes": {
      "agent": ["gpt-terra@medium", "deepseek-flash"],
      "triage": ["gpt-terra", "deepseek-flash"],
      "vision": ["gpt-terra", "glm-4.6v"]
    }
  },
  "plugins": {
    "xiaoqing_agent": {"enabled": true}
  }
}
```

插件默认关闭。路由写在顶层的 `ai.routes`，写法见[插件 route](06-configuration.md#插件-route)。`agent` 路由里的模型必须支持工具调用（`tools`）。

**常用说法和命令**

```text
小青，帮我在待办里加一条：明天下午三点交周报
小青，画一张 sin 和 cos 在 0 到 2π 的对比图（Bot 管理员）
小青，明天上午帮我查一下有没有新文章
/agent status
/agent stop all
/agent undo
/agent schedule
/agent approve <编号>
```

前三条直接对小青说。`/agent` 所有人都能用，`status` 看运行中的任务，`stop` 停止，`undo` 撤回最近一轮办事的对话，`schedule` 看和取消你排着的定时任务，`approve` 同意一件等你点头的事。`schedule` 在私聊里列出你排的全部，在群里只列你在这个群排的。`approve` 和 `reject` 只在私聊里用。Bot 管理员还可以用 `/agent model` 看或更换自己这段办事会话用的模型。

**权限**

Agent 用的是发起人此刻的权限，每次执行都会照常检查权限和场景。小青已有的命令和你直接发送时一样；Python、Shell 和文件读写跟随 `/shell`，SSH 跟随 `/ssh`，Codex 跟随 `/codex`，这三条命令在各自的 `plugin.json` 里声明为只给 Bot 管理员。Bot 管理员在私聊里还能让她去其他会话办事，例如看某个群的最近聊天、以她的身份说句话或撤回消息，这些操作都通过 `/channel` 完成。

**本机上的活（Bot 管理员）**

- 她可以在后台跑耗时的脚本或本地服务，一边跑一边检查，任务结束时全部停掉。
- 事情和某个技能对得上时，她先读那份 `SKILL.md` 再动手。她自己的技能放在 `data/xiaoqing_agent/skills/`；这台机器上共用的 `~/.agents/skills` 和 `~/.agent/skills` 默认也能用，可以用 `system_skills` 关掉。
- 在你指定的项目目录里干活时，她先读那里的 `AGENTS.md` 或 `CLAUDE.md`，中间文件留在自己的工作目录，不写进项目。

**办事的节奏**

- 你明确跟小青说话时，`triage` 路由先判断你是在闲聊、提出新任务、询问进度、要求停止，还是给正在做的任务补充要求。
- 任务在后台执行。`inline_wait_seconds`（默认 12 秒）内做完，结果就是这一轮的回复。没做完时，这一轮回复她动手时说的那句话（例如“我去查查”），没说就不回；任务转到后台继续，完成后她把结果发回原会话，群里先 @ 发起人。结果没发出去时，用 `/agent result` 补发。
- 同一个人在同一个会话里说“第二个”“把刚才那笔改成 15”，她接着前面的事办。隔 120 分钟没说话，或者发 `/agent new`，从头开始。事情走偏时，用 `/agent undo` 撤回最近一轮再接着说；已经写好的文件和执行过的操作不会撤销。
- 每个会话有长期保留的工作目录。群里的任务大家都能查看，只有发起人和 Bot 管理员能停止或补充。

**让她以后再做**

在私聊或群里都可以说“明天上午帮我查……”“每周一早上看看……”或“明天下午三点提醒我交报告”。她先排好定时任务，再答应你。到点后，她用你那时在这个会话里的身份执行。群里排的事，结果发回那个群并 @ 你。私聊里排的事，结果发到你的私聊，或者先放进你在 `xiaoqing_companion` 的账本，由她在合适的时候说。

你不在旁边，所以只有查询和提醒直接做。写入、删除、运行代码和以小青的身份对外发送，要看任务是在哪里排的：

- **私聊里排的**：先把将要执行的原内容私聊发给你，回“好”或发 `/agent approve` 加上编号同意后，只执行保存下来的那一次调用。私聊里的回答只根据你自己的原话判断，执行任务的模型不能替你同意。
- **群里排的**：不执行，也不留待你同意，她在回复里请你本人到群里说。

**费用和限制**

- 每句明确对她说的话都会调用一次 `triage` 路由的模型。办事时每一步调用一次 `agent` 路由的模型，一个任务默认最多 80 步、总共 30 分钟。
- 默认情况下，Bot 管理员的任务同时最多运行 3 个，其他人合计最多 4 个、每人最多 1 个，两份名额分开计算。名额满了会直接说明，不排队。

> [!WARNING]
> Bot 管理员通过 Agent 运行的 Python 和 Shell 使用小青进程的系统账户权限，`/shell` 的命令启用列表不适用于 Agent。任务结果会发回发起任务的会话，涉及敏感信息时请在私聊里处理。

全部设置、工具、定时任务的免问与过期规则和数据目录见 [XiaoQing Agent](../plugins/xiaoqing_agent/README.md)。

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

- 同一个群共用一份问答，私聊里每个人各有一份。消息要和问题完全相同才会命中。
- `/删除对话 <问题>` 会删除这个问题的全部回答。只想删一个回答，要在后面写完整回答。
- 没有匹配到问答时，插件通过 Core 调用 `chat` 插件的 `chat.reply`。
- `plugins.smalltalk.voice_probability` 决定纯文字回复有多大概率调用 `voice.synthesize_text` 转成语音。示例配置是 `0`，没写这个字段时是 `0.2`。

问答库的数量上限、操作记录和服务授权见 [Smalltalk README](../plugins/smalltalk/README.md)。

### `chat`：Coze 单轮对话

发 `/chat <问题>`，小青会把问题交给你在 Coze 上做好的智能体，再把答案回复到当前会话。每条 `/chat` 都是独立的一轮，不带上一轮的内容。所有人都能用，每个人和整个小青各有每日额度，默认是 20 次和 100 次。`smalltalk` 也通过它的 `chat.reply` 生成闲聊回复。

```text
/chat 用三句话解释快速射电暴
/gpt <问题>
/ai <问题>
/chat help
```

- 三个提问命令作用相同，问题长度为 1～2000 个字符。
- 先在 `secrets.plugins.chat` 里填写 Coze 的 `token` 和 `bot_id`，需要代理时再填 `proxy`。
- 你的问题会发送给 Coze，Coze 会保存这一轮对话。
- 额度在调用前先占住，拿到答案才扣除，出错或超时会退还。一次提问最多等 30 秒，全插件最多同时处理 2 个请求。

每日额度的字段、隐私边界和排障见 [Chat README](../plugins/chat/README.md)。

### `voice`：Azure Speech 语音合成

发 `/语音 你好，我是小青`，就会收到一条语音。所有人都能用，`smalltalk` 也可以通过它提供的 `voice.synthesize_text` 把回复转成语音。

```text
/语音 <文本>
/念 <文本>
/tts <文本>
/语音 help
```

三个合成命令作用相同，每次 1～500 个字符。使用前，管理员要在 `secrets.plugins.voice` 里填写 Azure Speech 的 `subscription_key`，区域和音色等其余字段都有默认值。

> [!WARNING]
> 插件不限制每个人的使用次数，每次重新合成都会用部署者的 Azure 资源，可能产生费用。相同文本和音色设置会直接使用缓存。

音色默认值、缓存和排障见 [Voice README](../plugins/voice/README.md)。

---

## 天文与科研

### `apod`：NASA 每日天文图

发 `/apod`，就能看到 NASA 当天的天文图片或视频链接，附带标题、说明、日期、署名和原页面链接。标题和说明保留 NASA 的英文原文，群聊和私聊都能用：

```text
/apod
/每日一天文图
/apod help
```

- 命令不带日期或关键词，只能查看当天的内容。视频日只给视频链接，不下载视频。
- 每天 13:30，定时任务把结果发到配置的目标群。目标群写在 `plugins.apod.schedules.apod_daily.group_ids`，没写时用通道的 `default_group_ids`。
- 在 `plugins.apod.offer_scopes` 里列出账本后，定时任务抓到图片时还会把标题、说明和图片递进这些账本，让小青在聊天里分享。默认不递，手动发 `/apod` 也不递。
- 页面和图片只走 HTTPS，每次重定向都会重新检查地址，响应大小、类型和图片尺寸也有限制。机器需要能访问 NASA 的页面和图片主机。

配置项、页面解析规则、缓存和排障见 [APOD README](../plugins/apod/README.md)。

### `arxiv_filter`：arXiv 兴趣筛选与摘要

发 `/arxiv`，插件会读取 arXiv `astro-ph/new` 的论文列表，用本机的模型挑出你可能感兴趣的论文，标为 `positive`。有权使用 Codex 时，Codex 的 `astro-ph` 会话还会为它们写中文摘要，写好后单独发来。

```text
/arxiv
/论文
/arxiv help
/arxiv feedback 2 不相关
```

- 群聊和私聊都能用，`/arxiv` 不要求管理员权限。写 Codex 摘要需要加载 `codex` 插件，并且发命令的人是 Bot 管理员，否则只返回论文列表。
- 回复会写明 arXiv 列表实际的发布日期，它可能与今天不同。
- `/arxiv feedback <序号|arXiv 编号> <相关|不相关>` 标记一篇已经筛出的论文。私聊的反馈只影响你自己，群里的反馈影响这个群。
- 工作日 10:00 至 19:30 每半小时检查一次，源站出现当天列表后筛选并推送到目标群。20:00 是最后一次检查，当天仍没有更新时发一条可能停更的通知。
- 每次定时检查筛出论文后，会按每本账（一个人或一个群）各自的反馈重排，再把排在最前的两篇递进它们的主动素材账本，让小青以后在聊天里提起。这一步不依赖群推送。
- 筛选需要你自己准备模型目录，模型不随源码发布。依赖用 `python -m pip install ".[arxiv-ml]"` 安装。

模型配置、定时任务、数据目录、推理命令和训练脚本见 [arXiv Filter README](../plugins/arxiv_filter/README.md)。

### `ads_paper`：SciX 文献调研与资料管理

用 `/paper` 查论文、看摘要和被引统计、找相关工作、导出引用。在私聊里，你还可以保存论文笔记、写作灵感、研究主题、截稿日期、SciX 作者身份和个人文献库。数据来自 NASA ADS 的继任服务 SciX，配置 AI 后可以生成中文摘要。

```text
/paper search abs:"fast radio burst" --rows 3
/paper author ^Zhang, Bing --sort citations
/paper abstract 2018NatAs...2..206B
/paper stats bibstem:NatAs collection:planetary
/paper cite 2401.12345 --format aastex
/paper note 2401.12345 注意这里的样本选择
/paper topics add fast radio burst
/paper deadline add FRB2026 2026-10-01
```

论文编号可以写 Bibcode、arXiv 编号、DOI，也可以直接贴 SciX、ADS、arXiv 或 doi.org 的链接。

- 检索、摘要、统计、引用和相关论文在群聊和私聊里都能用。笔记、写作灵感、研究主题、截稿日期、每日推荐、作者身份和文献库只能在私聊里用，各人的数据分开保存，不会在群里显示。
- 查询 SciX 的命令需要 SciX API Token，写在 `secrets.plugins.ads_paper.ads_token`。中文摘要还需要配置 AI 的 `summary` route，没有配置时 `/paper summarize` 会显示摘要原文。
- 删除笔记、写作灵感、研究主题和截稿日期时没有二次确认，删除后无法恢复。
- 每天 09:00 的定时任务 `ads_paper_offers` 用 `silent` 模式运行。它把引用了你论文的新文章、研究主题方向的新论文和一周内的截稿日期递进你私聊的主动素材账本，小青可以在私聊里提起，插件本身不发消息。要收到新引用，先用 `/paper me` 记下作者身份。

检索式、列表选项、摘要来源、数据文件和排障见 [ADS Paper README](../plugins/ads_paper/README.md)。

### `astro_tools`：天文计算工具箱

在聊天里换算天文单位、坐标和时间，根据红移计算宇宙学距离，也能查天体、公式和常数。例如，发 `/astro convert 3 Jy mJy` 会得到 `3.0 Jy = 3000 mJy`：

```text
/astro convert 3 Jy mJy
/astro time now
/astro coord 12:30:00 +15:00:00
/astro redshift 0.5
/astro formula calc schwarzschild 10
/astro formula dm
/astro obj jupiter
/astro const ly
```

- 群聊和私聊都能用，插件按输入即时计算，不保存数据。
- 计算依赖 Astropy 和 SciPy，查 SIMBAD 还要 `requests`，都随 `python -m pip install -e ".[astro]"` 安装。没有安装时，用到它们的计算会提示缺少依赖，太阳系内置资料不受影响。
- `/astro time` 里不带前缀的数字按大小识别为 Unix、JD 或 MJD，想避免误判就写成 `/astro time unix 1706616000`。
- `/astro redshift` 用 Planck18 宇宙学参数，范围是 `0 ≤ z ≤ 1100`。
- `/astro obj` 的太阳、月球和八大行星是内置资料，其他名称会查询 SIMBAD，需要访问外网，最多等 15 秒。

全部子命令、常数名和输入规则见 [Astro Tools README](../plugins/astro_tools/README.md)。

### `dict`：离线天文学中英词典

在本地查询天文学名词，支持中英互译，群聊和私聊都能用。词典是随项目发行的“英汉天文学名词数据库”`r241020`，查询不需要联网：

```text
/dict galaxy
/dict 星系
/dict "fast radio burst" --exact
/dict galaxy --page 2
/dict star --size 20 --page 3
/dict -- -example
```

例如，`/dict galaxy` 的第一条结果是 `galaxy → 星系`。回复还会给出总数、页码和下一页命令，复制命令就能翻页。

- 查询词里有汉字时查中译英，其余查英译中。多个词用空格隔开，词条要同时包含全部关键词。
- 完整匹配和前缀匹配的结果排在前面，同一级里短词在前。`--exact` 只显示完整匹配，没找到时最多给出 5 条相近词条。
- `--page` 查看指定页，`--size` 设置每页 1～100 条，默认 10 条。`--` 后面的内容全部当成查询词，适合查询以 `-` 开头的词。
- 词库所有权归中国天文学会，可以免费使用，商业用途和再发布需要另行授权。

选项别名、排序规则、输入限制和使用约定见 [Dict README](../plugins/dict/README.md)。

### `chime`：CHIME/FRB 重复暴目录

查询 CHIME/FRB 的重复快速射电暴目录，群聊和私聊都能用。定时任务发现新的重复暴或新脉冲时，会通知目标群。

```text
/chime
/chime list
/chime FRB20180916B
/chime help
```

| 命令 | 结果 |
|---|---|
| `/chime` | 与上次成功通知时保存的记录比较，列出新的重复暴和脉冲，各最多 5 个 |
| `/chime list` | 最近更新的 5 个 FRB |
| `/chime FRB20180916B` | 指定 FRB 的时间、DM、RA、DEC 和 SNR，名称要写完整 |

- 目录来自 CHIME/FRB 官方的 `catalog.chime-frb.ca`，运行小青的机器要能访问它。官方接口不可用时，查询和通知都取不到新数据。
- 每天 09:00 和 21:00 检查目录，向这个任务的目标群逐个发送更新。目标群写在 `plugins.chime.schedules.chime_check.group_ids`，没写时用通道的 `default_group_ids`。
- 通道已经接收消息但没有返回发送结果时，这个群也记为完成，避免重复公告，所以它可能漏收。明确发送失败的群留到下一次检查继续发送。
- 手动查询不影响定时通知的记录。

通知基线和各群的发送进度保存在 `data/chime/`。数据文件、网络限制和排障见 [CHIME README](../plugins/chime/README.md)。

---

## 执行、运维与服务器

这组插件会操作本机进程、远端主机或游戏服务器。Bot 管理员能执行的内容，最终受运行小青的系统账户、远端账号、允许访问的目录和网络权限限制。

> [!WARNING]
> 群里的命令输出全群都能看到。涉及密码、路径或服务器信息时，请在私聊里操作。部署时使用权限尽量小的账户，写明可以使用的目录，并限制网络访问。

### `codex`：Codex CLI 后台任务

Bot 管理员可以在私聊或群聊里把编程任务交给 Bot 主机上的 Codex CLI。任务在后台运行，做完后文字和图片会发回提交任务的聊天。

```text
/codex create my-project cwd:C:/workspace/project
/codex my-project 检查测试失败的原因
/codex status my-project
/codex list
/codex cancel my-project
/codex clear my-project
/codex delete my-project
```

第一条创建会话，第二条提交任务，第三条查看进度。每个会话标签都有自己的工作目录、Codex thread（连续对话）、队列和对话记录。同一标签的任务依次执行，不同标签可以同时执行，同时运行的总数默认是 2。`cancel` 取消当前任务，`clear` 清空排队的任务，`delete` 删除会话并把历史移到归档目录。

> [!WARNING]
> Codex 使用运行小青的系统账户，默认的 `sandbox`（文件访问限制）是 `workspace-write`，`approval_policy`（操作审批方式）是 `never`。`danger-full-access` 会放开沙箱，让它访问这个账户能访问的文件，请谨慎使用。群里的任务进度和结果全群可见。`delete` 没有二次确认，归档默认只保留 30 天，不能当作备份。

**其他插件交来的任务**

| 来源 | 任务和结果 |
|---|---|
| `arxiv_filter` | 每日论文摘要写好后发回收到推荐的聊天，并交给 `xiaoqing_companion` 的主动素材账本，让小青以后有机会提起 |
| `xiaoqing_life` | 旅行明信片在固定会话 `life-travel` 里绘制，结果交回网上生活插件收录 |
| `xiaoqing_agent` | 每个聊天会话使用一个 `agent-<范围摘要>`。`/xc reset` 时，这个 Codex 会话会连同对话记录、产物、历史归档和超长输出归档一起删除，不保留归档 |

除了每日论文摘要，其他任务的结果都不会交给账本。排队的任务只保存在内存里，关闭 Bot 时会被丢弃，正在运行的整棵进程树会停止。工作目录范围、资源上限、数据目录和 arXiv 摘要任务的规则见 [Codex README](../plugins/codex/README.md)。

### `shell`：本机单命令执行

Bot 管理员可以在私聊或群聊里，让运行小青的电脑执行一条命令，并把返回码和输出发回来。每条命令都在新进程里运行，上一条切换的目录和设置的环境变量不会带到下一条。

```text
/shell list
/shell help
/shell pwd
/shell ls -la
/shell git status --short
/shell python --version
```

`/sh` 和 `/exec` 与 `/shell` 等价。`list` 显示当前允许哪些命令，以及所选终端里能不能找到它们。命令链接、管道、命令替换、多行输入、追加重定向和 `rm -rf` 这类高风险写法会被拒绝，超时的命令会连同它启动的子进程一起结束。

> [!WARNING]
> 命令以运行 Bot 的系统账户执行，输出在群里全群可见。启用列表只用来减少误操作，不是安全沙箱：允许 Python 或 `cmd` 之后，它们仍能访问这个账户能访问的文件和网络。

终端选择、启用列表、超时和路径规则见 [Shell README](../plugins/shell/README.md)。

### `qingssh`：SSH 远程会话

Bot 管理员可以在私聊或群聊里连接已保存的 SSH 服务器，像在终端里一样继续执行命令、接收输出、终止远端命令和查看图片。服务器可以在聊天里添加，也可以从 Bot 主机的 `~/.ssh/config` 导入。

```text
/ssh list
/ssh add
/ssh import all
/ssh <服务器名>
/ssh status
/ssh disconnect
```

连接成功后，直接发送 POSIX Shell 命令，不用每次写 `/ssh`。`cd <路径>` 更改后续命令使用的目录，`showimg <路径或通配符> [--page N]` 下载并查看远端图片，`停止` 终止正在运行的整个远端命令，`退出` 关闭会话和连接。会话按用户、所在的私聊或群，以及服务器分开保存，空闲 10 分钟后自动结束。

> [!WARNING]
> 远端命令使用目标 SSH 账号的权限，群里的命令和输出全群可见，输出被截断时完整内容会保存在 Bot 主机的 `data/qingssh/command_outputs/`。插件严格核对 `~/.ssh/known_hosts` 里的主机指纹，没有记录或指纹变化时拒绝连接，新主机要先从可信渠道核对指纹再写入。密码只能在私聊里输入，保存在 Core 的密钥存储中。`/ssh remove` 没有二次确认，`/ssh status` 会列出所有用户的连接。

服务器信息在 `data/qingssh/servers.json`，跳板连接支持一级 `ProxyJump` 和格式可验证的 `ssh -W`。有权使用 `/ssh` 的人也可以让小青的 agent 执行远端命令，每次使用新的一次性连接。依赖安装、认证方式、输出上限和连接回收见 [QingSSH README](../plugins/qingssh/README.md)。

### `jupyter`：持久 Python 内核

Bot 管理员可以在私聊或群聊里运行 Python。多次执行共用一个内核，所以上一次定义的变量，下一次还能用，画出的图也会发回聊天：

```text
/py x = 6
/py print(x * 7)
/py -t 60 print("bounded")
/py repl
/kernel status
/kernel restart
```

第二条会输出 `42`。同一个用户在每个私聊或群里都有独立内核。`-t` 设置执行时限，默认 30 秒，可以改成 0.1～600 秒。`/py repl` 适合分几条消息输入一段较长的代码，用 `run` 执行，发送 `退出` 结束。`/kernel restart` 会清空所有变量，`/kernel shutdown` 关闭内核。

> [!WARNING]
> 代码以运行 Bot 的系统账户执行，能使用这个账户的文件、网络、CPU 和内存。群里的代码和输出全群可见。每次执行的代码量、文字输出、图片数量和大小，以及全局的内核数量都有上限，但它们不能代替系统权限隔离。

内核用到时才启动，闲置约 5 分钟后自动回收，里面的变量也会一起清空。需要先安装可选依赖 `python -m pip install -e ".[jupyter]"`，缺少时执行代码会提示依赖不可用。完整命令和全部上限见 [Jupyter README](../plugins/jupyter/README.md)。

### `minecraft`：Minecraft RCON 与日志转发

把一个私聊或群连到 Minecraft Java Edition 服务器后，大家可以在聊天窗口和游戏里互相说话，也能查看在线玩家。插件通过 RCON（Minecraft 服务端自带的远程命令接口）发送命令，每个私聊或群有自己的一条连接。

```text
/mc connect default
/mc status
/mc list
/mc say 大家好
/mc tell Steve 你好
/mc run time set day
/mc disconnect
```

`connect`、`disconnect` 和 `run` 只给 Bot 管理员，`status`、`list`、`say`、`tell` 在已连接的私聊或群里所有人都能用。`say` 和 `tell` 在游戏里显示发言人在当前通道的昵称，消息里的目标选择器和命令只显示成文字，不会执行。

服务器地址写在 `config.plugins.minecraft.servers.<配置名>`，同名的 RCON 密码写在 `secrets.plugins.minecraft.<配置名>`。配置 `log_file` 后，插件每 5 秒检查一次日志，把玩家聊天、加入、离开、死亡和进度转发到连接所在的私聊或群，群还必须是 `check_log` 定时任务的目标群。

> [!WARNING]
> RCON 用明文传输密码和命令。正式使用时，请只监听本机地址、使用 SSH 隧道，或放在受保护的网络里。`/mc run` 把内容原样交给服务器执行，能更改游戏、踢人或关闭服务器，超时或连接中断时服务器可能已经执行了命令。群里任何人都能用 `/mc status` 看到服务器地址和端口。

目标群设置、转发额度和排障见 [Minecraft README](../plugins/minecraft/README.md)。

---

## 内容与外部服务

### `url_parser`：单 URL 网页预览

消息里只有一个链接时，插件会自动发出网页标题、描述和预览图，不需要命令：

```text
https://example.com/article
```

链接必须以 HTTP 或 HTTPS 开头，前后不能有其他文字。私聊里直接发就行。群里默认需要先点名小青，群被设为安静时不会触发。

标题来自网页的 `<title>`，描述来自标准 description、Open Graph 或 Twitter Card，图片来自 `og:image` 或 `twitter:image`。三者都没有时不回复。插件只读网页最初返回的 HTML，需要运行脚本或登录才能看到的内容无法预览。

读取页面和图片时都不带登录信息，也不会访问内网地址，每次请求和重定向都会重新检查。页面最多读 2 MiB，预览图最多 5 MiB，图片缓存保留 7 天。标题、描述和图片的选择顺序，以及支持哪些网页，见 [URL Parser README](../plugins/url_parser/README.md)。

### `github`：GitHub Trending

查看 GitHub 官方 Trending 页面上的日、周和月热门仓库。直接发 `/github` 会看到当日榜单，每个仓库有名称、语言、星数、描述和链接：

```text
/github
/github daily
/github weekly
/github monthly
/github help
```

也可以用 `/gh` 和 `/trending`。聊天窗口最多显示 10 个仓库，每次查询都会重新抓取页面。

每天 08:30，插件把每日榜单推送到目标群。每天 09:30，它还会挑出名称、描述或语言里含有关键词的前两个项目，交给主动素材账本，让小青在聊天里提起。这一步默认关闭，需要在 `plugins.github.offer_scopes` 里列出账本。服务器访问不了 GitHub 时，可以在 `config/secrets.json` 里配置 HTTP 或 HTTPS 代理。目标群、关键词、历史文件和代理规则见 [GitHub README](../plugins/github/README.md)。

### `earthquake`：地震快讯

查看中国地震台网速报微博的最新快讯，群聊和私聊都能用。手动查询不限震级，不影响自动通知。定时任务也会把 4.0 级及以上的新快讯发到目标群。

```text
/earthquake
/earthquake latest
/earthquake help
```

- 快讯有图时，图片附在文字后面。
- 定时任务每 5 分钟检查一次，目标群写在 `plugins.earthquake.schedules.poll.group_ids`，没写时用通道的 `default_group_ids`。
- 目标群全部有结论后才推进读取位置。明确失败的群下次重试，明确成功或结果未知的群记为完成，结果未知的群可能漏收。
- 微博响应、正文和图片都有大小限制，图片只从新浪图片的 HTTPS 域名下载。

> [!WARNING]
> 这里的快讯可能延迟或遗漏，只用来提醒你，不能代替地震预警。做应急决定前，请查看中国地震台网和所在地的官方渠道。

读取位置、状态文件和网络限制见 [Earthquake README](../plugins/earthquake/README.md)。

### `flickr`：公共摄影发现与浏览

浏览 Flickr 今日精选、搜索公开照片、查看 Flickr Commons，也可以看指定用户的公开照片和公开相册。发 `/flickr` 会先看到今日精选的第一张，再发 `/flickr more` 继续看：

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

每条回复都包含作者、许可和 Flickr 原图页。搜索默认不限许可，也可以用 `--license cc` 或 `--license public-domain` 筛选。

> [!NOTE]
> 能在这里看到照片，不代表你可以随意复制或使用。请遵守照片页面写明的权利条件。

浏览结果按私聊用户或“群 + 用户”分开保存，15 分钟后失效。`/flickr more` 默认继续 1 张，一次最多 5 张。使用前，先在 `secrets.plugins.flickr.api_key` 里填 Flickr API Key。完整命令、API Key 申请入口、许可和排障见 [Flickr README](../plugins/flickr/README.md)。

### `twitter`：X/Twitter 图片缓存

插件先把指定账号的图片保存到本地，再随机发给大家。发 `/twimg` 会收到一张本轮还没发过的图片，所有图片都发过后重新开始一轮：

```text
/twimg
/twitter
/推特
/tw_fetch
/抓取推特
```

前三个命令作用相同，所有人都能用，只读本地缓存，不会临时联网。`/tw_fetch` 和 `/抓取推特` 只给 Bot 管理员，会在后台抓取新图，完成后通知发起会话。如果发 `/twimg` 时提示缓存为空，请管理员先抓取一次。

每天 03:00，定时任务 `twitter_fetch` 也会在后台抓取一次，不向群发消息。抓到新图时，最新的一张可以交给主动素材账本，让小青在聊天里分享，默认不递，需要在 `plugins.twitter.offer_scopes` 里列出账本。

使用前，管理员要在 `secrets.plugins.twitter` 里填目标账号的 `user_id`，以及访问 X 时间线接口所需的 `headers` 和 `cookies`，网络受限时再填 `proxy`。X 的接口和认证要求可能变化，认证信息失效时抓取会失败。账号凭据、允许的媒体域名、缓存上限和排障见 [Twitter README](../plugins/twitter/README.md)。

### `signin`：影视飓风远端签到

用部署者填写的有赞／影视飓风账号签到。大家共用这一份账号凭据，只有 Bot 管理员可以手动执行：

```text
/signin yingshi
/签到 yingshi
/signin y
/signin help
```

前三条作用相同。成功后会显示签到说明、累计次数和奖励。每天 00:30 插件也会自动签到一次，把结果发到目标群。

使用前，在 `secrets.plugins.signin.yingshijufeng` 里填写 `app_id`、`kdt_id`、`access_token` 和 `sid`。自动签到会使用你的第三方账号，请确认符合有赞与影视飓风的服务条款。配置层级、目标群和排障见 [Signin README](../plugins/signin/README.md)。

### `adnmb`：A 岛公开浏览与 Feed

在聊天里看 A 岛时间线、板块、串和回复，还可以管理自己的匿名订阅。先发 `/adnmb -f` 看有哪些板块，再用 `-m` 打开一个板块：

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

每个用户的订阅列表都由一个匿名 UUID 标识。它由种子和用户标识算出。你可以用 `secrets.plugins.adnmb.uuid` 设置全实例使用的种子，没设时用插件的图片缓存目录作为种子。

> [!WARNING]
> 没设 `uuid` 时，移动数据目录会改变每个人的订阅身份，已有的订阅列表就看不到了。需要长期保留时，请先设置 `uuid`。

插件只能浏览公开内容和管理匿名订阅，登录和发帖回复都已禁用。图片缓存、定时任务里的确认规则和排障见 [ADNMB README](../plugins/adnmb/README.md)。

---

## 工具与娱乐

### `choice`：随机选择

拿不定主意或要抽奖时，把选项发给小青，群聊和私聊都能用：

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

查 526 种中国传统色或恒星颜色，也可以给当前群或私聊添加自定义色。需要看颜色时，加 `--picture` 可以生成 PNG 色卡。

```text
/color 乳白
/color #66CCFF --picture
/color list [页码]
/color search <关键词> [--page 页码]
/color random
/color G2V
/color stars [筛选词]
/color add <名称> <RGB或HEX>
```

例如，`/color 乳白` 会给出 `#f9f4dc` 以及对应的 RGB、CMYK 和拼音。直接查询时，插件能认出名称、无声调拼音、HEX、三个数字的 RGB、四个数字的 CMYK 和主序星光谱型。

如果 RGB、HEX 或 CMYK 没有完全匹配的记录，插件会找到最接近的收录色并显示色差。例如 `/color #66CCFF` 会找到“涧石蓝”。

- 群聊和私聊都能查询。只有 Bot 管理员能添加或删除自定义色（`/color delete <名称>`）。
- 自定义色按会话保存：群里的每个成员都能查到本群的，私聊的只给自己。每个群或私聊最多 200 条，颜色名可以含空格，要加引号。
- 目录和搜索每页 20 种颜色，回复里给出可以直接复制的翻页命令。
- 生成色卡需要 `matplotlib` 和 `numpy`，没有安装时只返回文字。

输入格式、数据来源和排障见 [Color README](../plugins/color/README.md)。

### `wolframalpha`：Wolfram|Alpha 计算

把数学、物理、化学、单位换算或公开数据问题发给 Wolfram|Alpha，结果会直接回复给你。所有人都能用：

```text
/alpha 1+1
/wa sin(pi/4)
/alpha --mode=step integrate x^2
/alpha --mode=complete population of China
```

默认只返回简短的文字答案。`--mode=step` 返回解题步骤，`--mode=complete`（也可以写 `--mode=cp`）返回完整结果。问题最多 500 个字符，回复最长 2400 个字符，超出会截断。使用前，管理员要在 `secrets.plugins.wolframalpha.appid` 里填 App ID，问题会发送到 Wolfram|Alpha 的服务器。接口地址、超时和排障见 [Wolfram|Alpha README](../plugins/wolframalpha/README.md)。

### `guess_number`：猜数字会话

在群聊或私聊里玩一局猜数字。先选难度，再直接发送数字：

```text
/猜数字
/猜数字 简单
/猜数字 困难
/猜数字 地狱
/猜数字 status
/猜数字 restart
```

不写难度时按普通难度开始：1～100，7 次机会。简单是 1～50、10 次，困难是 1～200、8 次，地狱是 1～1000、10 次。每次猜完后，小青会告诉你数字偏大还是偏小，以及剩余次数和当前范围。只能用半角数字，格式错误不会减少机会。发 `状态` 可以看进度，发 `退出` 可以结束，`/猜数字 restart` 会按普通难度重开一局。3 分钟没有新消息时，游戏会自动结束。每个人在每个私聊或群里最多有一局，其他插件正在等你回复时不能开始。输入规则见 [Guess Number README](../plugins/guess_number/README.md)。

### `qingpet`：群聊宠物养成

在群里领养一只宠物，每天喂食、清洁和陪它玩。你也可以训练、探索、装扮，或者和其他群友互动。每个群的宠物、用户、背包、经济、社交、活动和交易互不相通。群管理员可以设置功能、创建活动，以及管理参与玩法的群成员。

先在群里试试：

```text
/宠物 领养 小白
/宠物 状态
/宠物 喂食 apple
/宠物 探索 森林
/宠物 商店
/宠物 互访 @用户标识
/宠物 任务
/宠物 帮助
```

领养后会得到一颗宠物蛋。状态会显示五项属性、阶段、经验、金币、装扮和称号。训练、探索和互访有冷却和每日次数，小游戏只有冷却，太快重复会提示剩余时间。在私聊里用时，如果你只有一只宠物，插件会自动找到它所在的群。在多个群里都有宠物时，把群号写在子命令后、其他参数前。

群里默认没有开启交易，需要群管理员发 `/宠物 管理 配置 设置 trade_enabled true`。`管理` 下的命令只能在群里用，群主、群管理员和 Bot 管理员可以用。一个群 10 秒内最多接受 5 条宠物命令，超过的命令不会得到回复。

> [!WARNING]
> `重置` 会重置指定成员的宠物状态，`删除` 会永久删除宠物，都不能自动撤销。命令末尾写上 `确认` 才会执行，没写时只显示提醒。

状态衰减提醒、展示会和周活动结果以 Core 的 `targeted` 模式发到相应的群，需要先配置目标群。完整命令和别名、冷却、价格、成长门槛、群配置、数据位置以及首次部署检查见 [QingPet README](../plugins/qingpet/README.md)。

### `echo`：回显与问候示例

想确认小青能收到并回复消息，可以发 `/echo 你好`，她会回 `你好`：

```text
/echo <文本>
/回显 <文本>
/hello
/你好
```

`/echo` 原样回显文本，最多 3000 个字符，保留换行和制表符，不带文本时显示帮助。`/hello` 向发送者问好。群聊和私聊都能用。

插件没有配置、凭据、数据文件和定时任务。想写一个最简单的插件，可以从 [Echo README](../plugins/echo/README.md) 看起。

### `example_source`：接入约定的示例来源

这个示例插件让你在私聊里托小青给别人带句话。它按[接入一个新来源](03-plugin-development.md#接入一个新来源)里的三件事编写，随仓库发行，但默认不加载（`plugin.json` 的 `enabled` 是 `false`）。

```text
/relay send <用户标识> <内容>
/relay list
/带话 ...
```

- `send` 先保存这句话，再递进对方的主动素材账本，让小青在私聊里找机会说。账本关着时，只保存内容。它的 `effect` 是 `send`，没人在场的定时任务执行它前，会先等主人同意。
- `list` 让收件人自己查看。它的 `effect` 是 `read`，可以直接执行。
- 命令只在私聊里用。对方在私聊里重置后，带给他的话也会删除。

启用方法、数据位置和测试见 [Example Source README](../plugins/example_source/README.md)。

---

## 命令入口速查

下表按各插件的 `plugin.json` 列出全部顶层命令，以及它们的别名、权限和可用场景。直达某个子命令的快捷入口写在所属命令那一行。想看子命令、参数和示例，可以发 `/help <命令>`。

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
| `bot_core` | `/link` | 公开 | 私聊 |
| `bot_core` | `/unlink` | 公开 | 私聊 |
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
| `pendo` | `/pendo`；快捷入口 `/日程`、`/待办`、`/日记`（等同 `/pendo event`、`/pendo todo`、`/pendo diary`） | 公开 | 私聊 |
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
| `wechat_secretary` | `/wx` | 机主本人（要是 Bot 管理员） | 私聊 |
| `wolframalpha` | `/alpha`、`/wolfram`、`/wa`、`/计算` | 公开 | 私聊、群聊 |
| `xiaoai` | `/xiaoai`、`/小爱`、`/米家` | Bot 管理员 | 私聊 |
| `xiaoqing_agent` | `/agent` | 公开（`model` 要 Bot 管理员，工具按发起人权限） | 私聊、群聊 |
| `xiaoqing_chat` | `/xc` | 公开 | 私聊、群聊 |
| `xiaoqing_chat` | `/channel` | Bot 管理员 | 私聊 |
| `xiaoqing_companion` | `/companion`、`/主动` | 公开（群里开关本群的账本要群管理员） | 私聊、群聊 |
| `xiaoqing_life` | `/life` | Bot 管理员 | 私聊、群聊 |
| `xiaoqing_memory` | `/mem` | Bot 管理员 | 私聊 |

---

## 定时任务总表

时间默认按 `config.timezone` 计算（默认 `Asia/Shanghai`）。任务自己指定时区时例外，例如 `xiaoqing_life` 的旅行明信片按北京时间运行。

“投递”表示结果发到哪里：

| 投递方式 | 结果发到哪里 |
|---|---|
| `broadcast` | 把同一条结果发到这个任务的全部目标群 |
| `targeted` | 插件逐条指定发到哪个群或私聊。群必须在这个任务的目标群里，私聊发到对方的主账号 |
| `reply` | 回到发起请求的那个会话。私聊记着当时是谁从哪个通道问的，那个账号后来解绑了就不发 |
| `silent` | 只执行任务，不发消息 |

`broadcast` 和 `targeted` 使用同一份目标群设置，按下面的顺序选用第一份：

1. 部署配置的 `plugins.<插件名>.schedules.<任务 ID>.group_ids`。写空列表时，这个任务不会发到任何群。
2. 任务条目里的 `group_ids`。
3. 各通道的 `default_group_ids`。

例如，只把 APOD 发到一个群，可以在 `config/config.json` 里这样写：

```json
{
  "plugins": {
    "apod": {
      "schedules": {
        "apod_daily": {
          "group_ids": ["qq:123456789"]
        }
      }
    }
  }
}
```

下表的“任务 ID”就是配置里的名字。投递规则的完整说明见[插件开发指南的调度字段](03-plugin-development.md#调度字段)。

| 插件 | 任务 ID | 时间 | 投递 | 作用 |
|---|---|---|---|---|
| `ads_paper` | `ads_paper_offers` | 每天 09:00 | `silent` | 把临近的截稿日期、新引用和符合研究兴趣的论文递进个人主动素材账本 |
| `apod` | `apod_daily` | 每天 13:30 | `broadcast` | 推送当日天文图 |
| `arxiv_filter` | `check_10_00`、`check_10_30`、`check_11_00`、`check_11_30`、`check_afternoon` | 工作日 10:00 至 19:30 每半小时 | `broadcast` | 检查当日列表并推送推荐。前四个任务各检查一次，`check_afternoon` 从 12:00 开始每半小时检查 |
| `arxiv_filter` | `final_check_12_00` | 工作日 20:00 | `broadcast` | 当日最后一次检查 |
| `chime` | `chime_check` | 每天 09:00、21:00 | `targeted` | 检查重复暴目录更新 |
| `earthquake` | `poll` | 每 5 分钟 | `targeted` | 推送 4.0 级及以上新快讯 |
| `github` | `daily` | 每天 08:30 | `broadcast` | 推送 daily Trending |
| `github` | `github_offers` | 每天 09:30 | `silent` | 把 daily Trending 上命中关键词的热门项目递进主动素材账本（写了 `offer_scopes` 才抓取） |
| `minecraft` | `check_log` | 每 5 秒 | `targeted` | 转发服务器日志事件 |
| `pendo` | `pendo_reminders` | 每分钟 | `targeted` | 日程与待办提醒 |
| `pendo` | `pendo_daily_briefing` | 每分钟 | `targeted` | 用户本地时间的每日简报 |
| `pendo` | `pendo_diary_reminder` | 每分钟 | `targeted` | 用户本地时间的日记提醒 |
| `pendo` | `pendo_migrate_todos` | 每小时 05 分 | `targeted` | 用户本地日期跨天后顺延昨日未完成的计划待办（每人每天一次） |
| `pendo` | `pendo_prune_operation_logs` | 每天 00:15 | `silent` | 清理过期操作日志、撤销快照与已确认的提醒历史 |
| `pendo` | `pendo_weekly_finance_summary` | 每分钟 | `targeted` | 用户本地周日 21:00 财务周报 |
| `pendo` | `pendo_month_end_finance_summary` | 每分钟 | `targeted` | 用户本地月末 21:00 财务月报 |
| `pendo` | `pendo_cleanup_demo_data` | 每 6 小时的 15 分 | `silent` | 清理过期 Web Demo 数据 |
| `qingpet` | `qingpet_decay` | 每分钟 | `targeted` | 宠物状态衰减 |
| `qingpet` | `qingpet_daily_reset` | 每天 00:00 | `silent` | 每日状态重置 |
| `qingpet` | `qingpet_trade_expiry` | 每 5 分钟 | `silent` | 结算到期交易挂单 |
| `qingpet` | `qingpet_pet_show_settlement` | 每分钟 | `targeted` | 结算到期展示会 |
| `qingpet` | `qingpet_weekly_activity` | 周一 10:00 | `targeted` | 结算周活动 |
| `qingssh` | `cleanup` | 每分钟 | `silent` | 断开已没有活跃会话的 SSH 连接 |
| `signin` | `yingshi` | 每天 00:30 | `broadcast` | 影视飓风每日签到 |
| `twitter` | `twitter_fetch` | 每天 03:00 | `silent` | 后台抓取新图 |
| `wechat_secretary` | `wechat_secretary.inbox` | 每 3 秒 | `targeted` | 处理微信新消息，把草稿私聊发给机主。`enabled` 打开后才生效 |
| `xiaoai` | `xiaoai_auth_health` | 每 30 分钟 | `targeted` | 检查米家与小爱授权，自动续期；需要重新登录时私聊提醒 |
| `xiaoqing_chat` | `xiaoqing_chat.daily_life` | 每天 05:30 | `silent` | 按人设与作息安排角色今天的生活小事 |
| `xiaoqing_chat` | `xiaoqing_chat.life_memes` | 每小时 07、37 分 | `silent` | 把 `xiaoqing_life` 收集的梗图导入表情库（由 `life.enable_life_memes` 控制） |
| `xiaoqing_chat` | `xiaoqing_chat.memory_sync` | 每小时 13、43 分 | `silent` | 同步各会话的待推送消息与记忆更新，服务恢复后继续补推 |
| `xiaoqing_chat` | `xiaoqing_chat.proactive` | 每 5 分钟 | `targeted` | 在冷清的群里以群友身份主动开口，也在私聊里主动联系账本开着的人。由 `proactive.enabled` 控制，发行的行为配置默认打开 |
| `xiaoqing_chat` | `xiaoqing_chat.urgent_proactive` | 每分钟 | `targeted` | 账本刚收下重要度很高或快到期的素材时，马上按主动开口的规则检查那个会话。没有新素材时不做事。它按自己的任务 ID 选目标群，如果单独设置了 `xiaoqing_chat.proactive` 的群，也要给它设置相同的群 |
| `xiaoqing_chat` | `xiaoqing_chat.life_followups` | 每 5 分钟 | `reply` | 看完朋友发来的视频后，在小青醒着时回原会话说一两句（由 `life.enable_watch_requests` 控制） |
| `xiaoqing_life` | `xiaoqing_life.tick` | 每 15 分钟 | `silent` | 按作息、预算和兴趣决定要不要上网，需要时在后台进行。检查后把新经历写入统一记忆。`enabled` 打开后才生效，默认关闭 |
| `xiaoqing_life` | `xiaoqing_life.travel` | 北京时间每个整点 | `silent` | 当天还没有旅行明信片时，在后台请 Codex 绘制并收录。`enabled` 与 `travel_enabled` 都打开后才生效 |
| `xiaoqing_memory` | `xiaoqing_memory.tick` | 每 30 分钟 | `silent` | 保存记忆的取用次数。到了夜间或积压够多时，在后台整理有新事件的范围。夜间还会每天更新一次自我页、核对内容并清理全部范围。`enabled` 关闭时不整理 |

Pendo 的简报、日记提醒和财务总结虽然每分钟检查一次，但会按每位用户自己的时区决定什么时候发送。

---

## 插件数据与备份

每个插件的数据默认在 `data/<plugin_name>/`，具体有哪些文件见插件自己的 README。`data/` 下面还有 Core 自己的数据：

| 文件 | 内容 |
|---|---|
| `identity.sqlite3` | 账号绑定和网页登录 |
| `user_schedules.json` | 用户让小青安排的定时任务 |
| `scheduled_receipts/` | 已经发出、还没结算的定时消息 |
| `forget_pending.json` | 还没清完的遗忘请求 |

最省事的做法是停掉小青，把整个 `data/` 连同隐藏文件一起复制。要在运行时备份，或只备份一部分，就按数据的保存方式处理：

| 类型 | 示例 | 备份重点 |
|---|---|---|
| SQLite | Pendo、QingPet、Core 的 `identity.sqlite3` | 用 SQLite 的备份接口，并检查副本的完整性 |
| 原子 JSON（先写好再整体替换） | Chat、Smalltalk、CHIME、Earthquake | 每份数据只有一个文件，直接备份 |
| 媒体缓存 | APOD 图片、网页预览图、颜色示例图、合成的语音 | 可以不备份，缺少的文件会在用到时重新下载或生成 |
| 会话与产物 | Codex、XiaoQing Agent | 索引、对话、归档和任务输出一起备份 |
| 模型文件 | arXiv Filter | `plugins/arxiv_filter/best_model/` 里的配置、权重和 tokenizer，它们不在 `data/` 下 |

配置和密钥在 `config/`，也要一起备份。同步源码不会带上数据和密钥。

> [!WARNING]
> Bot 运行时用 SQLite 备份接口取得一致快照，不要直接复制正在写入的数据库文件。

---

## 插件验证

改动插件后，运行这个插件自己的测试，再用命令冒烟脚本在临时目录里检查私聊和群聊的命令：

```bash
python -m pytest -q tests/plugins/<plugin_name>
python scripts/run_command_matrix.py
```

继续查阅：

- [插件开发指南](03-plugin-development.md)
- [配置详解](06-configuration.md)
- [消息处理流程](08-message-flow.md)
