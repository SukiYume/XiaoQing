# 📒 XiaoQing Companion

XiaoQing Companion 是小青的主动素材账本。每个人、每个群各有一本：各插件发现可以跟这个人或这个群说的事时递进来，账本按到期时间和以往的结局排好序，经 `companion.material` 提供给 `xiaoqing_chat`；说过之后有没有人接话经 `companion.report_outcome` 报回来，之后的排序跟着变。

`xiaoqing_chat` 的主动开口每次定时检查时经 `companion.enabled_scopes` 取开着的账本：私聊主动联系只找账本开着的人，群的账本开着时它的素材也进这个群的主动开口。用了哪几件、之后有没有人接，聊天报回来。有人开关一本账时，本插件经 `chat.ledger_switched` 马上告诉聊天，聊天从下一条消息起按新的开关记节律。聊天怎么用这些素材见 [XiaoQing Chat 的主动开口](../xiaoqing_chat/README.md#-生活连续性)。

本插件不发消息、不调模型、不读聊天记录。账本默认关着。插件不在时私聊主动联系没有人可找；群聊主动开口、聊天、记忆和办事照常工作。

---

## ✨ 账本

| 范围 | 账本 |
|---|---|
| `u<QQ号>` | 这个人的，只用于和他的私聊 |
| `g<群号>` | 这个群的，只用于这个群 |

范围写法和 `xiaoqing_memory` 相同，账本没有 `global`。人和群的账本结构完全一样，走同一段代码。递给某个人的素材不会出现在群里，反之亦然；一本账的素材编号在另一本里不认。

一本账有四样：

| 内容 | 说明 |
|---|---|
| 开关 | 这本账开没开。自己设过时按自己设的，没设过时按配置的 `default_on` |
| 收件箱 | 各插件递来、还没说的素材。过期的在读的时候移出收件箱，另外再留一天，只用来认过期前取走起草、过期后才报说出的那条；条数有上限，满了时排在最后的那条让位 |
| 说过的素材 | 每条记编号、来源插件、种类、`dedupe_key`、说出的时刻和有没有算过有人接，留 30 天。来源的定时任务反复递同一件事时据它认出说过，有人接话的回报也据它找到那一条 |
| 结局统计 | 按（来源插件, 种类）计：说了几次、有人接了几次 |

开口的时间、次数和活跃时段归 `xiaoqing_chat`，关于人和群的事实归 `xiaoqing_memory`，账本不另存一份。

### 排序

排序只有一条规则：到期时间（`due_at`）在两小时之内的（含已经过了、还没过期的）按到期先后排最前；其余按 `importance × 接话比例` 从高到低，同分时先递来的在前。接话比例是这一组（来源插件, 种类）的 `(有人接的次数 + 1) / (说过的次数 + 2)`：没说过时是 1/2，说得越多越接近实际的比例。种类是递的插件自己起的名字，账本不认识任何一种，只把它当分组键。

---

## 🔧 命令

| 用法 | 别名 | 说明 |
|---|---|---|
| `/companion status [范围]` | `状态` | 她对你（群里是本群）的了解，见下文 |
| `/companion on [范围]` | `开`、`开启` | 打开这本账，开始收递来的素材 |
| `/companion off [范围]` | `关`、`关闭` | 关上这本账，递来的素材不再收 |

顶层命令也可以写成 `/主动`；不带子命令等同 `status`，子命令写错时显示用法。

| 谁、在哪 | 能看 | 能开关 |
|---|---|---|
| 任何人，私聊 | 自己的账本 | 自己的账本 |
| 群成员，群聊 | 本群的账本 | 不能 |
| 群主、群管理员、Bot 管理员，群聊 | 本群的账本 | 本群的账本 |
| Bot 管理员，私聊里写了范围 | 任何一本（只有账本那一段） | 任何一本 |

### `status`

一处列出她为发命令的人所在的范围（私聊里是他本人，群里是这个群）记着的东西。除了账本，各段都在查看时经 Core 向它的插件取，只读、不复制；哪个插件不在、关着或出错，就少那一段：

| 段 | 来自 | 内容 |
|---|---|---|
| 记忆页 | `xiaoqing_memory`（`memory.page`） | 这一页原样放在最前（含“在做的事”一节）；还没有时写“还没有” |
| 账本 | 本插件 | 开关（没自己设过时标出“按配置的默认”）、还没说的素材条数，按（来源插件, 种类）说过几次、有人接了几次 |
| 论文反馈 | `arxiv_filter`（`arxiv.feedback`） | 这本账标了几篇相关、几篇不相关 |
| 节律 | `xiaoqing_chat`（`chat.rhythm`） | 通常有人说话的钟点（按记下的消息条数）；还不够 168 条时说按活跃时段 |
| 定时任务和待批准项 | `xiaoqing_agent`（`agent.overview`），只在私聊里 | 排着几条、最近一条什么时候，等他点头的有几件 |

各插件只按 Core 签发的主体给发命令的人自己的那份，所以 Bot 管理员写了别的范围时只有账本那一段。

---

## 🧩 递素材：`companion.offer`

任何插件都能递素材，不用改 Core 和本插件。现在递素材的有 `arxiv_filter`（每天筛出的论文）、`ads_paper`（新引用、研究兴趣方向的新论文、快到的截稿日期）、`codex`（arXiv 每日摘要）和 `pendo`（到点的日程和待办、每日简报），各自递什么见它们的 README。在自己的 `plugin.json` 里声明：

```json
"uses_services": ["companion.offer"]
```

发现值得说的事时用 `core.plugin_base.offer_material` 递（它调用 `context.capabilities.companion.offer`）：

```python
from core.plugin_base import offer_material

result = await offer_material(
    context,
    {
        "scope"     : "u123456789",
        "kind"      : "mail.reply_needed",
        "title"     : "导师的邮件还没回",
        "dedupe_key": "message-42",
        "due_at"    : 1764000000,
    },
)
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `scope` | 是 | `u<QQ号>` 或 `g<群号>` |
| `kind` | 是 | 种类，递的插件自己起名，至多 64 字；结局统计按它和来源插件分组 |
| `title` | 是 | 一句话说是什么事，至多 200 字 |
| `dedupe_key` | 是 | 在同一个来源里标识同一件事，至多 200 字 |
| `detail` | 否 | 起草时的材料，至多 2000 字；它是工具来源的文字，只用于这一次起草，不当成事实写进记忆 |
| `source_ref` | 否 | 指回来源的标识（链接、编号），至多 500 字 |
| `importance` | 否 | 0 到 1 的数，默认 0.5 |
| `due_at` | 否 | 事情发生或截止的时刻，Unix 秒 |
| `expires_at` | 否 | 过了就不再说的时刻，Unix 秒；到了就从收件箱里去掉 |

Core 把调用方插件名写进载荷的 `caller`，账本据它记素材的来源，调用方自己填的同名字段无效。

| 返回 | 含义 |
|---|---|
| `{"accepted": true, "id": 编号}` | 收下了 |
| `{"accepted": false, "reason": "off"}` | 账本关着，丢弃 |
| `reason` 为 `duplicate`，带已有那条的 `id` | 同一来源的同一 `dedupe_key` 还在收件箱里，或者 30 天内说过 |
| `reason` 为 `expired` | 递来时已经过期 |
| `reason` 为 `daily_limit` | 这个来源最近 24 小时递进这本账、还没说的已经到上限 |
| `reason` 为 `inbox_full` | 收件箱满了，新来的这一条排在最后 |
| `{"error": 说明}` | 载荷不合约定，说明里写明是哪个字段 |

按表里的顺序判断，重复先于过期：过期的素材已经离开收件箱，来源在过期之后把同一件事原样再递一次，回 `duplicate` 就是说过了，回 `expired` 就是没说（Pendo 交出的每日简报据此决定要不要补发模板简报）。

载荷写错时回 `error`、不抛异常：服务回调抛出的异常会算进本插件的失败次数，连续失败会熔断，所有来源都递不进来。本插件不在或出错时 `companion.offer` 会抛出异常；`offer_material` 这时返回 `None` 并记一条 INFO（没声明、超时也一样），载荷写错时记一条警告，调用方照常运行。

### 给 Pendo Web 的两项

`companion.ledger` 与 `companion.switch` 只给 `pendo`，在 Pendo Web 的“小青”页上用。范围是服务上下文里 Core 签发的主体所在的范围（网页上就是登录的人自己的 `u<QQ号>`），载荷里写的范围不算。

- `ledger({})` 返回 `{"scope", "enabled", "default", "offers", "outcomes"}`：`default` 为真表示自己没设过、按配置的默认；`offers` 是排好序的收件箱（关着时也列出之前收下的）；`outcomes` 是 `{来源插件: {种类: {"spoken", "engaged"}}}`。
- `switch({"on": 真或假})` 设开关，返回开关后的 `ledger`；`on` 不是布尔值时回 `{"error": 说明}`。

### 和聊天之间的四项

`companion.material`、`companion.report_outcome` 与 `companion.enabled_scopes` 只给 `xiaoqing_chat`，反过来 `chat.ledger_switched` 由 `xiaoqing_chat` 提供、只给本插件，调用方都由 Core 服务表固定。

- `enabled_scopes({})` 返回 `{"scopes": [范围, ...]}`（按范围排序）：自己设开的账本，加上 `default_on` 里自己没设关的。聊天据此决定私聊主动联系谁、哪些群有素材、哪些会话记节律。
- `material({"scope": ...})` 返回 `{"enabled": 开没开, "offers": [按排序的素材]}`，每条素材带着收下时的全部字段和 `id`；账本关着时 `offers` 为空。
- `report_outcome({"scope": ..., "spoken": [编号], "engaged": [编号]})`：`spoken` 是这次说了的素材，离开收件箱、记进说过的素材，所在组说过的次数加一，过期不到一天的也认（过期前取走起草、过期后才确认发出的照样记上，来源之后再递同一件事回 `duplicate`）；`engaged` 是说了之后有人接话的素材，所在组有人接的次数加一，每条只算一次。说出后一天内没报 `engaged` 的按没人接。重复报、不认识的编号不计，账本关着时不统计。返回 `{"enabled", "spoken", "engaged"}`，后两项是这次实际计入的条数。
- `chat.ledger_switched({"scope": ..., "on": 真或假})`：`/companion on|off`（包括 Bot 管理员写了范围的）和 `companion.switch` 每次设了开关之后，本插件告诉聊天哪本账、开关后是什么状态，聊天马上开始或停止为这个会话记节律，已记下的不删。聊天不在、关着、超时（5 秒）或出错时只记一条 INFO（`peer_unavailable`），开关照样生效。配置里的 `default_on` 改了不通知：本插件不订阅配置，聊天下一次定时检查经 `enabled_scopes` 取开着的账本时按新的默认。

---

## ⚙️ 配置

`config/config.json` 的 `plugins.xiaoqing_companion`：

```json
"xiaoqing_companion": {
  "default_on": ["u123456789"],
  "max_inbox_offers": 30,
  "max_offers_per_source_per_day": 10
}
```

| 字段 | 默认 | 说明 |
|---|---|---|
| `default_on` | `[]` | 默认开着的账本（`u<QQ号>` / `g<群号>`）。不在这里的默认关，自己设过开关的账本按自己设的。写错的范围会记一条 `config.default_on_invalid` 警告 |
| `max_inbox_offers` | `30` | 一本账还没说的素材最多几条（1–200） |
| `max_offers_per_source_per_day` | `10` | 同一个来源插件最近 24 小时递进同一本账、还没说的素材最多几条（1–100） |

改完 `/reload` 后下一次调用生效。仓库里的示例配置把 `default_on` 留空 `[]`，照抄示例装好的实例不会主动私聊任何人；要默认开的人或群写成 `u<QQ号>` / `g<群号>`，写在本机的 `config/config.json` 里。

---

## 📁 数据

```text
data/xiaoqing_companion/
└── ledgers/<范围>.json   # 一本账：开关（设过才有）、收件箱（连同过期不到一天的）、说过的素材、结局统计
```

用 Core 的原子存储写入，`.bak` 与主文件同一代：主文件坏了时恢复出最后一次写入的样子，开关也是最后设的。关着的账本不收素材，递来的素材不会让它建出文件。`plugin.json` 声明了忘掉一个范围的 `forget`：有人 `/xc 重置` 时 Core 调用入口模块的 `forget(scope, context)`，删掉这本账（主文件和备份），范围写错时抛出 `ValueError`。

---

## 🧪 测试

```powershell
python -m pytest tests/plugins/xiaoqing_companion tests/core/test_app_companion_capabilities.py -q
```

覆盖开放与封闭的服务契约、Core 写入的调用方、开关的默认值和权限、每次开关都告诉聊天而聊天不在时照样开关、开着的账本列表、主文件坏了时恢复出最后设的开关、去重、两种上限、过期、过期前起草过期后才报的说出、排序、结局统计、人和群的隔离、删掉一本账，以及 `status` 按主体汇总各插件的那几段。`ledger` 和 `switch` 由 `tests/plugins/pendo/test_pendo_web_xiaoqing.py` 经真实的 Pendo Web 路由覆盖。聊天怎么取用和回报，由 `tests/plugins/xiaoqing_chat` 里的主动开口测试接上真的账本覆盖。
