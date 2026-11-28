# 📒 XiaoQing Companion

XiaoQing Companion 是小青的主动素材账本。每个人、每个群各有一本：各插件发现可以跟这个人或这个群说的事时递进来，账本按到期时间和以往的结局排好序，经 `companion.material` 提供给 `xiaoqing_chat`；聊天把消息交给传输之前经 `companion.claim` 认领要说的素材，说出去了没有、说了之后有人接还是被推开，经 `companion.report_outcome` 报回来，之后的排序跟着变。

`xiaoqing_chat` 的主动开口每次定时检查时经 `companion.enabled_scopes` 取开着的账本：私聊主动联系只找账本开着的人，群的账本开着时它的素材也进这个群的主动开口。有人开关一本账时，本插件经 `chat.ledger_switched` 马上告诉聊天，聊天从下一条消息起按新的开关记节律。聊天怎么用这些素材见 [XiaoQing Chat 的主动开口](../xiaoqing_chat/README.md#-生活连续性)。

本插件不发消息、不调模型、不读聊天记录。账本默认关着。插件不在时私聊主动联系没有人可找；群聊主动开口、聊天、记忆和办事照常工作。

---

## ✨ 账本

| 范围 | 账本 |
|---|---|
| `u<QQ号>` | 这个人的，只用于和他的私聊 |
| `g<群号>` | 这个群的，只用于这个群 |

范围写法和 `xiaoqing_memory` 相同，账本没有 `global`。人和群的账本结构完全一样，走同一段代码。递给某个人的素材不会出现在群里，反之亦然；一本账的素材编号在另一本里不认。

一本账有五样：

| 内容 | 说明 |
|---|---|
| 开关 | 这本账开没开。自己设过时按自己设的，没设过时按配置的 `default_on` |
| 收件箱 | 各插件递来、还没说的素材，过期的在读的时候去掉。条数有上限，见下文的两种上限 |
| 在途 | 聊天交给传输之前认领下、正在发的素材，每条记着这次认领的 `token` 和租约到期时刻。在途的不再给聊天、不被上限挤掉、过了期也留着等结局；报了说出、带着同一个 `token` 报了放开，或者认领的租约（两分钟）到了，就不再在途，那时已经过期的按过期去掉 |
| 说过的素材 | 每条记编号、来源插件、种类、`dedupe_key`、说出的时刻和说出后的结局（有人接、被推开，或者还没有），留 30 天。来源的定时任务反复递同一件事时据它认出说过，结局的回报也据它找到那一条 |
| 结局统计 | 按（来源插件, 种类）计：说了几次、有人接了几次、被明确推开几次 |

开口的时间、次数和活跃时段归 `xiaoqing_chat`，关于人和群的事实归 `xiaoqing_memory`，账本不另存一份。

### 排序

排序只有一条规则：到期时间（`due_at`）在两小时之内的（含已经过了、还没过期的）按到期先后排最前；其余按 `importance × 接话比例` 从高到低，同分时先递来的在前。接话比例是这一组（来源插件, 种类）的 `(有人接的次数 + 1) / (说过的次数 + 推开的次数 + 2)`：没说过时是 1/2，说得越多越接近实际的比例；被明确推开的一次既算说过、又算推开，比只是没人接压得更低。种类是递的插件自己起的名字，账本不认识任何一种，只把它当分组键。

### 两种上限

一本账还没说的素材最多 `max_inbox_offers` 条；同一个来源插件最近 24 小时递进来、还没说的最多 `max_offers_per_source_per_day` 条。两种上限是同一条规则：一组素材连同新递来的那条多出上限时，组里排在最后的未认领素材让位；让位的是新来的那条，就不收。先看这个来源的条数，再看整个收件箱。所以一个来源前一天递的论文还占着名额时，它新递来的临近截稿照样排进来，让这个来源排在最后的那篇让位。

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
| 账本 | 本插件 | 开关（没自己设过时标出“按配置的默认”）、还没说的素材条数，按（来源插件, 种类）说过几次、有人接了几次、被推开几次 |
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
| `reason` 为 `duplicate`，带已有那条的 `id` 和 `in_flight` | 同一来源的同一 `dedupe_key` 30 天内说过、聊天此刻认领着它，或者账本开着时还在收件箱里；`in_flight` 为真表示聊天此刻认领着它、正在发 |
| `{"accepted": false, "reason": "off"}` | 账本关着，丢弃 |
| `reason` 为 `expired` | 递来时已经过期 |
| `reason` 为 `daily_limit` | 这个来源最近 24 小时递进这本账、还没说的已经到上限，新来的这一条排在这个来源的最后 |
| `reason` 为 `inbox_full` | 收件箱满了，新来的这一条排在最后 |
| `{"error": 说明}` | 载荷不合约定，说明里写明是哪个字段 |

按表里的顺序判断，重复先于开关和过期。说过的、在途的不论开关都回 `duplicate`：她已经说了或者正在说，说完之后本人关上账本也一样。收件箱里等着的那条关着时不会说，关着时回 `off`。过期的素材已经离开收件箱，来源在过期之后把同一件事原样再递一次，回不在途的 `duplicate` 就是说过了，回在途的 `duplicate` 就是聊天正在发、还没有结局，回 `off` 或 `expired` 就是没说（Pendo 交出的每日简报据此决定要不要补发模板简报）。

载荷写错时回 `error`、不抛异常：服务回调抛出的异常会算进本插件的失败次数，连续失败会熔断，所有来源都递不进来。本插件不在或出错时 `companion.offer` 会抛出异常；`offer_material` 这时返回 `None` 并记一条 INFO（没声明、超时也一样），载荷写错时记一条警告，调用方照常运行。

### 撤回：`companion.retract`

来源里的事删了或改了（日程取消、截稿改期），用 `core.plugin_base.retract_material(context, {"scope": ..., "dedupe_key": ...})` 撤回自己递的那条，返回 `{"retracted": 撤掉的条数}`；要在 `uses_services` 里声明 `companion.retract`。只撤调用方自己递的（Core 写入的 `caller`），聊天正在发的那条（在途）不撤，不论账本开着没有。改期后的新内容换一个 `dedupe_key` 再递。超时、失败和载荷写错的处理与 `offer_material` 一样，日志是 `companion.retract_unavailable` 和 `companion.retract_rejected`。

### 给 Pendo Web 的两项

`companion.ledger` 与 `companion.switch` 只给 `pendo`，在 Pendo Web 的“小青”页上用。范围是服务上下文里 Core 签发的主体所在的范围（网页上就是登录的人自己的 `u<QQ号>`），载荷里写的范围不算。

- `ledger({})` 返回 `{"scope", "enabled", "default", "offers", "outcomes"}`：`default` 为真表示自己没设过、按配置的默认；`offers` 是排好序的收件箱（关着时也列出之前收下的，在途的也在内）；`outcomes` 是 `{来源插件: {种类: {"spoken", "engaged", "declined"}}}`。
- `switch({"on": 真或假})` 设开关，返回开关后的 `ledger`；`on` 不是布尔值时回 `{"error": 说明}`。

### 和聊天之间的五项

`companion.material`、`companion.claim`、`companion.report_outcome` 与 `companion.enabled_scopes` 只给 `xiaoqing_chat`，反过来 `chat.ledger_switched` 由 `xiaoqing_chat` 提供、只给本插件，调用方都由 Core 服务表固定。

- `enabled_scopes({})` 返回 `{"scopes": [范围, ...]}`（按范围排序）：自己设开的账本，加上 `default_on` 里自己没设关的；主文件缺失或损坏的账本按关（见[数据](#-数据)），别的账本照常列出。聊天据此决定私聊主动联系谁、哪些群有素材、哪些会话记节律。
- `material({"scope": ...})` 返回 `{"enabled": 开没开, "offers": [按排序的素材]}`，每条素材带着收下时的全部字段和 `id`；账本关着时 `offers` 为空，在途的不在里面。
- `claim({"scope": ..., "ids": [编号]})`：聊天把消息交给传输之前的最后一刻，认领这条消息要说的素材，返回 `{"enabled": 开没开, "claimed": [获准的编号], "token": 这次认领的标识}`（`claimed` 按请求的顺序）。账本此刻开着时，收件箱里此刻没过期、也没被认领着的那几条获准；没获准的素材不该跟着这条消息说出去。每次调用一个新的 `token`，记在这次获准的每一条上，一条也没获准（包括账本关着）时是空串；聊天保存它，报放开时带上。获准的在途两分钟（`CLAIM_LEASE_SECONDS`）：一次投递连同回执通常十几秒内有结局（OneBot 动作的响应默认最多等 15 秒），结局一直不来（进程中途退出）时素材两分钟后回到收件箱，别的发送者可以重新认领，Pendo 的每日简报也最多晚这么久补发模板。
- `report_outcome({"scope": ..., "spoken": [编号], "engaged": [编号], "declined": [编号], "released": [编号], "token": 认领时的标识})`，五项都可以省略。`spoken` 是这次说了的素材：还在收件箱里的（在途的过了期也算）离开收件箱和认领，记进说过的素材，所在组说过的次数加一，来源之后再递同一件事回 `duplicate`；话已经说出去了，不看 `token`。`engaged` 是说了之后有人接话的，`declined` 是说了之后对方明确推开这件事的；每条说过的素材只记一个结局，所在组对应的次数加一，说出后一天内没报结局的按没人接。`released` 是投递失败或结果未知的：此刻仍归 `token` 这次认领的立刻放开，素材回到收件箱，那时已经过期的按过期去掉。租约到了之后别的发送者重新认领了同一件时，旧发送者迟到的放开不动新的认领；不带 `token` 的放开不了任何一条，认领等租约到了自己结束。`token` 不是文字时回 `error`。不论账本开着没有都照记：话已经说出去了，关着时说出的素材再打开也不会再给出。重复报、不认识的编号不计。返回 `{"enabled", "spoken", "engaged", "declined", "released"}`：`enabled` 是此刻的开关，其余是这次实际计入的条数。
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
| `max_inbox_offers` | `30` | 一本账还没说的素材最多几条（1–200），多出时的让位见[两种上限](#两种上限) |
| `max_offers_per_source_per_day` | `10` | 同一个来源插件最近 24 小时递进同一本账、还没说的素材最多几条（1–100），同上 |

改完 `/reload` 后下一次调用生效。仓库里的示例配置把 `default_on` 留空 `[]`，照抄示例装好的实例不会主动私聊任何人；要默认开的人或群写成 `u<QQ号>` / `g<群号>`，写在本机的 `config/config.json` 里。

---

## 📁 数据

```text
data/xiaoqing_companion/
└── ledgers/<范围>.json   # 一本账：开关（设过才有）、收件箱、在途的认领、说过的素材、结局统计
```

用 Core 的原子存储写入，`.bak` 与主文件同一代。主文件缺失或损坏（读不懂，或者语法合法但根不是对象，例如 `[]`）时，其余内容照备份恢复，开关一律按关：显式写成 `"enabled": false` 落盘，记一条警告 `ledger_recovered_off`。备份也读不出时这本账同样按关，不落回 `default_on`；主文件和备份都不存在才是一本新账，按 `default_on`。坏的只是这一本，别的账本照常读写。这时说不清最后设的开关是什么（上一版写入的备份比主文件旧一代），恢复时偏向退出，本人关上的账本不会被旧备份或配置的默认重新打开；要再开就 `/companion on`。关着的账本不收素材，递来的素材不会让它建出文件。`plugin.json` 声明了忘掉一个范围的 `forget`：有人 `/xc 重置` 时 Core 调用入口模块的 `forget(scope, context)`，删掉这本账（主文件和备份），范围写错时抛出 `ValueError`。

---

## 🧪 测试

```powershell
python -m pytest tests/plugins/xiaoqing_companion tests/core/test_app_companion_capabilities.py -q
```

覆盖开放与封闭的服务契约、Core 写入的调用方、开关的默认值和权限、每次开关都告诉聊天而聊天不在时照样开关、开着的账本列表、上一版和这一版写下的关闭存档在主文件缺失、损坏、根不是对象、两份都坏时都按关恢复而别的账本照常列出、去重（关着时仍认出说过的和在途的）、两种上限和让位（在途的不让位）、撤回、认领的在途和租约、`token` 只放开自己那次认领、过期前认领过期后才报的说出、过期、排序（含推开）、结局统计（关着时照记、组里缺的计数按 0、说过的记录里缺的结局按还没有）、人和群的隔离、删掉一本账，以及 `status` 按主体汇总各插件的那几段。`ledger` 和 `switch` 由 `tests/plugins/pendo/test_pendo_web_xiaoqing.py` 经真实的 Pendo Web 路由覆盖；每日简报在到期边界上与聊天的各种先后（含说完后关账、在途时关账、账本一时或一直答不上来）由 `tests/plugins/pendo/test_pendo_scheduled_runtime.py` 覆盖。聊天怎么取用、认领和回报，由 `tests/plugins/xiaoqing_chat` 里的主动开口测试接上真的账本覆盖。
