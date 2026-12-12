# XiaoQing Companion

你关注的方向今天出了一篇新论文，或者日历里有一场会快开始了。这些事由不同插件发现，但要在合适的时候由小青跟你说。`xiaoqing_companion` 把这些候选事项（下文叫**素材**）记在一本**主动素材账本**里，排好顺序后交给聊天插件。

账本默认关着，每个人、每个群各有一本。你可以这样管理自己的账本：

1. 在私聊里发送 `/companion on`，开始接收其他插件交来的素材。
2. 发送 `/companion status`，查看账本开关和还没说的素材。
3. 不想继续时，发送 `/companion off`。

群账本由谁开关，见下方[命令](#命令)一节的权限表。

> [!NOTE]
> 打开自己的账本，也表示聊天插件可以在私聊里主动联系你。除了账本里的素材，它也可能因为别的由头找你，例如到期的话头。最终说不说、什么时候说由聊天插件决定，具体条件见[聊天插件的主动开口](../xiaoqing_chat/README.md#生活连续性)。

聊天插件每次定时检查时，通过 `companion.enabled_scopes` 找到开着的账本。私聊主动联系只找账本开着的人。群账本开着时，其中的素材也可以用于这个群的主动开口。下面三种情况会让它提前收到通知，或读取更多信息：

- **有人开关账本**：本插件通过 `chat.ledger_switched` 马上告诉聊天。从下一条消息起，聊天按新的开关记节律，也就是这个会话通常在什么时间有人说话。
- **收下重要或快到期的素材**：本插件通过 `chat.urgent_offer` 告诉聊天。聊天不等下一次定时检查，尽快看一眼这个会话。
- **聊天正在起草**：它通过 `companion.context` 读取这个人此刻的状态，包括今天的日程和忙不忙、论文反馈、定时任务和待批准项的条数，以及近 30 天对素材的反应。

本插件不发消息、不调用模型，也不读聊天记录。没有安装它时，私聊主动联系没有人可找；群聊主动开口、聊天、记忆和办事照常工作。

---

## 账本

你的私聊账本和每个群的账本分开保存。你的素材不会出现在群里，群里的素材也不会出现在你的私聊。一本账里的素材编号在另一本账里无效。

| 范围 | 账本 |
|---|---|
| `u-2-qq-gezdg` | 这个人的，只用于和他的私聊 |
| `g-2-qq-gq2tm` | 这个群的，只用于这个群 |

范围写法和 `xiaoqing_memory` 相同，但账本没有 `global`。人和群的账本结构一样，使用同一段代码。一本账保存四类内容：

| 内容 | 说明 |
|---|---|
| 开关 | 这本账是否打开。自己设过时按自己的设置，没设过时按配置里的 `default_on` |
| 收件箱 | 各插件交来、还没说的素材，过期的在读取时去掉。条数有限制，见[两种上限](#两种上限) |
| 在途 | 聊天已经认领、正在等待发送结果的素材。每次认领有效两分钟，到期仍没有结果就自动回到收件箱 |
| 说过的素材 | 每条记编号、来源插件、种类、标签、`dedupe_key`、递来时刻、说出时刻和说出后的结局（有人接、被推开，或者还没有），保留 30 天。附带的图片不记 |

去重、记录结局，以及按（来源插件，种类）或标签计算近 30 天的统计，都直接使用“说过的素材”，不再单独保存一份统计。

主动说话的时间、次数和活跃时段由 `xiaoqing_chat` 保存，关于人和群的事实由 `xiaoqing_memory` 保存。账本不另存这些内容。

### 排序

假设收件箱里有一篇论文和一场半小时后的日程，日程先说。只要到期时间 `due_at` 在两小时以内，这条素材就排在最前，先到期的在前。`due_at` 已经过去、但 `expires_at` 还没到的素材也算在内。

其余素材按下面的分数从高到低排列，分数相同时，先交来的在前：

```text
分数 = importance × 接话比例 × 标签因子
```

私聊里只分享一条素材时，五分钟内的“细说一下”等顺承追问也计作接话，之后由聊天或办事插件回答均可。群聊和更晚的回应需要能对应到话题。每条素材只结算一次回应。

**接话比例** 统计同一来源、同一种类的素材在近 30 天的反应。

```text
接话比例 = (有人接的次数 + 1) / (说过的次数 + 推开的次数 + 2)
```

- 这类素材还没说过时，比例是 1/2。说得越多，结果越接近实际的接话比例。
- 对方明确推开时，这次既算说过，也算推开。因此它比只是没人接更能降低分数。

**标签因子** 只看素材的标签里近 30 天说过的那些。每个标签都按上面的公式算接话比例，取平均值后乘以 2，数值大于 0 且小于 2。没有标签，或者这些标签近 30 天都没说过时，因子为 1。

这样，即使两条素材的来源和种类相同，常被接话的标签（例如 `llm`）也会排得更靠前，常被推开的标签（例如 `crypto`）会往后排。种类和标签由提交素材的插件命名，账本只用它们分组，不理解具体含义。

### 两种上限

账本依次检查两种上限：

1. 同一个来源插件最近 24 小时交来的素材，最多 `max_offers_per_source_per_day` 条。已经说过的和还在收件箱里的都算。
2. 一本账还没说的素材最多 `max_inbox_offers` 条。

每种情况超出上限时，去掉这一组里排在最后的未认领素材。如果轮到新来的那条，就不收它。

---

## 命令

| 用法 | 别名 | 说明 |
|---|---|---|
| `/companion status [范围]` | `状态` | 她对你（群里是本群）的了解，见下文 |
| `/companion on [范围]` | `开`、`开启` | 打开这本账，开始收递来的素材 |
| `/companion off [范围]` | `关`、`关闭` | 关上这本账，递来的素材不再收 |

顶层命令也可以写成 `/主动`。不带子命令等同 `status`，子命令写错时显示用法。

| 谁、在哪 | 能看 | 能开关 |
|---|---|---|
| 任何人，私聊 | 自己的账本 | 自己的账本 |
| 群成员，群聊 | 本群的账本 | 不能 |
| 群主、群管理员、Bot 管理员，群聊 | 本群的账本 | 本群的账本 |
| Bot 管理员，私聊里写了范围 | 任何一本（只有账本那一段） | 任何一本 |

### `status`

在私聊里发送时，它列出小青对你的了解；在群里发送时，列出她对这个群的了解。账本由本插件提供，其余内容都在查看时通过 Core 读取，不另存副本。某个插件没安装、关闭或出错时，只少它对应的一段。

| 段 | 来自 | 内容 |
|---|---|---|
| 记忆页 | `xiaoqing_memory`（`memory.page`） | 显示画像简介和各小节内容，私聊含当前的 Pendo 安排。 |
| 账本 | 本插件 | 开关（没自己设过时标出“按配置的默认”）、还没说的素材条数，按（来源插件, 种类）说过几次、有人接了几次、被推开几次 |
| 今日日程 | `pendo`（`pendo.day_summary`），只在私聊里 | 今天几项日程、接下来的几场，未完成和逾期的待办条数 |
| 论文反馈 | `arxiv_filter`（`arxiv.feedback`） | 这本账标了几篇相关、几篇不相关 |
| 节律 | `xiaoqing_chat`（`chat.rhythm`） | 通常有人说话的钟点（按记下的消息条数）；还不够 168 条时说按活跃时段 |
| 定时任务和待批准项 | `xiaoqing_agent`（`agent.overview`），只在私聊里 | 排着几条、最近一条什么时候，等他点头的有几件 |

各插件只按 Core 签发的主体（代表谁在调用、所在会话的身份凭据），返回发命令的人当前范围内的内容。所以 Bot 管理员查看其他范围时，只能看到账本那一段。

---

## 递素材：`companion.offer`

新插件发现一件值得说的事时，可以通过 `companion.offer` 放进账本，不需要改 Core 或本插件。目前有下面这些来源。它们各自提交什么、放进哪本账，见相应插件的 README：

| 来源插件 | 递什么 | `kind` | `tags` |
|---|---|---|---|
| `arxiv_filter` | 每天筛出的论文 | `paper` | 领域 `astro-ph`，加上标题里出现的关键词 |
| `ads_paper` | 新引用、研究兴趣方向的新论文、快到的截稿日期 | `citation`、`topic_paper`、`deadline` | 种类本身；研究兴趣方向的新论文再加上研究兴趣关键词 |
| `codex` | arXiv 每日摘要 | `arxiv_daily_summary` | `arxiv`、`astro-ph` |
| `pendo` | 到点的日程和待办、每日简报 | 日程和待办是条目类型（`event`、`task`），简报是 `briefing` | 日程和待办是 `schedule`，简报是 `briefing` |
| `xiaoqing_agent` | 定时任务中适合稍后再说的结果 | `schedule_result` | 无 |
| `github` | 每日 Trending 上命中关键词的至多两个热门项目 | `trending` | `github`，加上命中的关键词 |
| `apod` | 每天定时抓到的天文图，带本地缓存图（`media`） | `apod` | `astronomy`、`apod` |
| `twitter` | 一轮抓取里最新的一张新图，带本地缓存图（`media`），重要度 0.4，每本账每天至多一张 | `meme_pic` | `meme`、`fun` |
| `example_source` | 私聊中托小青带给收件人的话，需启用示例插件 | `relay.note` | 无 |

你的插件只需要做两件事。先在 `plugin.json` 里声明：

```json
{
  "uses_services": [
    "companion.offer"
  ]
}
```

再用 `core.sdk.plugin_base.offer_material` 提交素材，它会调用 `context.capabilities.companion.offer`：

```python
from core.sdk.plugin_base import offer_material

result = await offer_material(
    context,
    {
        "scope"     : "u-2-qq-gezdgnbvgy3tqoi",
        "kind"      : "mail.reply_needed",
        "title"     : "导师的邮件还没回",
        "dedupe_key": "message-42",
        "due_at"    : 1764000000,
    },
)
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `scope` | 是 | `u-2-qq-gezdg` 或 `g-2-qq-gq2tm` |
| `kind` | 是 | 种类，由提交素材的插件命名，至多 64 字。结局统计按它和来源插件分组 |
| `title` | 是 | 一句话说是什么事，至多 200 字 |
| `dedupe_key` | 是 | 在同一个来源里标识同一件事，至多 200 字。再次提交时保持不变，账本才能认出重复 |
| `detail` | 否 | 起草时的材料，至多 2000 字。它是工具来源的文字，只用于这一次起草，不当成事实写进记忆 |
| `source_ref` | 否 | 指回来源的标识，例如链接或编号，至多 500 字 |
| `importance` | 否 | 0 到 1 的数，默认 0.5 |
| `due_at` | 否 | 事情发生或截止的时刻，Unix 秒 |
| `expires_at` | 否 | 过了就不再说的时刻，Unix 秒；到了就从收件箱里去掉 |
| `tags` | 否 | 主题标签的列表，如 `["ai", "agent"]`、`["meme"]`：至多 5 个，每个不能为空、至多 24 字。收下时去掉首尾空白、转成小写、去重，排序见[上文](#排序) |
| `media` | 否 | 附带的本地图片 `{"path": 路径, "caption": 说明}`：`path` 不能为空、至多 500 字，`caption` 可以省略、至多 200 字；也可以写 `null`。聊天说这件事时可以把图一起发出 |

Core 会把调用方的插件名写进 `caller`，账本据此记录素材来源。调用方自己填写的 `caller` 无效。

| 返回 | 含义 |
|---|---|
| `{"accepted": true, "id": 编号}` | 收下了 |
| `reason` 为 `duplicate`，带已有那条的 `id` 和 `in_flight` | 是同一来源的同一 `dedupe_key`，具体情况见下文。`in_flight` 为真表示聊天此刻认领着它、正在发 |
| `{"accepted": false, "reason": "off"}` | 账本关着，丢弃 |
| `reason` 为 `expired` | 递来时已经过期 |
| `reason` 为 `daily_limit` | 近 24 小时收到的待说和已说素材合计达到来源上限，新素材没有留下 |
| `reason` 为 `inbox_full` | 收件箱满了，新来的这一条排在最后 |
| `{"error": 说明}` | 字段不符合约定，说明里写明是哪个字段 |

**重复素材怎么判断**

账本先检查字段写法，再检查重复、开关、过期和数量限制。下面三种情况都算重复：

- 30 天内已经说过：不论账本开着还是关着，都返回 `duplicate`。
- 聊天正在发送：不论账本开着还是关着，都返回 `duplicate`，并设置 `in_flight`。
- 还在收件箱里：账本开着时返回 `duplicate`。账本关着时不会说它，返回 `off`。

过期且没有认领的素材已经离开收件箱。来源插件可以再提交一次，根据返回判断那件事现在怎样：

| 再提交时返回 | 说明 |
|---|---|
| `duplicate`，`in_flight` 为假 | 已经说过 |
| `duplicate`，`in_flight` 为真 | 聊天正在发送，还没有结局 |
| `off` 或 `expired` | 还没有说 |

**提交失败时会怎样**

字段写错时，服务返回 `error`，不会抛出异常。Core 会把服务回调抛出的异常算作插件失败；连续失败达到限制后会触发熔断，Core 暂时停止调用插件。返回错误可以避免一个来源写错字段后，所有来源都无法提交。

`companion.offer` 在本插件不可用或出错时会抛出异常。使用 `offer_material` 时，这些情况以及没声明或调用超时（5 秒）都返回 `None`。没有声明时不记日志，其余情况记一条 INFO。字段写错时返回带 `error` 的结果，并记一条警告，来源插件都可以继续运行。

### 撤回：`companion.retract`

如果一篇论文不再需要提起，来源插件可以通过 `companion.retract` 撤回自己提交过的 `dedupe_key`。它只能撤回还没有被聊天认领的素材，并返回实际撤回的条数。已经交给传输、正在发送的素材不能撤回，最后按真实的发送结果处理。

### 给 Pendo Web 的两项

Pendo Web 的“小青”页使用 `companion.ledger` 和 `companion.switch`。这两项只给 `pendo` 使用。范围取自 Core 签发的主体，在网页上就是登录者自己的 `u-2-qq-gezdg`，请求里填写的范围不算。

- `ledger({})` 返回 `{"scope", "enabled", "default", "offers", "outcomes", "tag_outcomes"}`：
  - `default` 为真，表示没有自己设过开关，正在使用配置的默认值。
  - `offers` 是排好序的收件箱。账本关着时，之前收下的素材也会列出；正在发送的素材也在其中。
  - `outcomes` 是近 30 天按 `{来源插件: {种类: {"spoken", "engaged", "declined"}}}` 统计的结局。
  - `tag_outcomes` 是近 30 天按 `{标签: {"spoken", "engaged", "declined"}}` 统计的结局。一条素材有几个标签，就计进几个组。
- `switch({"on": 真或假})` 设置开关，返回设置后的 `ledger`。`on` 不是布尔值时，返回 `{"error": 说明}`。

### 和聊天之间的七项

`companion.material`、`companion.context`、`companion.claim`、`companion.report_outcome` 和 `companion.enabled_scopes` 只给 `xiaoqing_chat` 使用。反过来，`chat.ledger_switched` 和 `chat.urgent_offer` 由 `xiaoqing_chat` 提供，只给本插件使用。Core 的服务表固定了这些调用关系。

**读取账本**

- `enabled_scopes({})` 返回 `{"scopes": [范围, ...]}`，按范围排序。它包含用户自己打开的账本，以及在 `default_on` 里、用户没有手动关闭的账本。主文件缺失但备份还在，或主文件损坏时，这本账按关闭处理（见[数据](#数据)），别的账本照常列出。聊天据此决定私聊主动联系谁、哪些群有素材，以及为哪些会话记录节律。
- `material({"scope": ...})` 返回 `{"enabled": 开没开, "offers": [按排序的素材]}`。每条素材包含收下时的全部字段和 `id`。账本关着时，`offers` 为空。正在发送的素材不在其中。
- `context({"scope": ...})` 返回这个范围此刻的状态：`{"enabled", "busy_now", "summary", "schedule", "paper_feedback", "agent", "engagement"}`。`xiaoqing_chat` 主动开口和回复私聊时，只读取这些信息，不另存副本：

  | 字段 | 来自 | 内容 |
  |---|---|---|
  | `schedule` | `pendo`（`pendo.day_summary`），只在私聊里 | 今天几项日程、还没开始的几场、未完成和逾期的待办条数、此刻忙不忙、离下一场开始还有几分钟 |
  | `paper_feedback` | `arxiv_filter`（`arxiv.feedback`），只在私聊里 | `{"relevant", "irrelevant"}`：这个人标了几篇相关、几篇不相关 |
  | `agent` | `xiaoqing_agent`（`agent.summary`），只在私聊里 | `{"schedules", "approvals"}`：他排着几条定时任务、几件等他点头的事，只有条数 |
  | `busy_now` | `schedule` 里 Pendo 的判断 | 此刻有日程在进行，或下一场 30 分钟之内开始；没有 `schedule` 时为假 |
  | `engagement` | 本插件 | 近 30 天按（来源插件, 种类）的结局统计，和 `ledger` 的 `outcomes` 相同 |
  | `summary` | 以上各段 | 几行字：今日日程和忙不忙一行，定时任务和待批准项、论文反馈、近期互动倾向各一行，没有内容的不写 |

  前三项外部信息同时读取，每项最多等 2 秒。某个插件没安装、关闭、超时或出错时，对应字段为 `null`，其他字段照常返回。没有签发读取能力时不记日志；调用过程中出错或超时时，记一条 INFO `peer_unavailable`。

  聊天的定时任务以系统主体调用，没有这个人的身份。因此，论文反馈和 agent 的条数由 Core 用他此刻在私聊里的无人值守主体读取。两个插件仍只按这个主体返回他本人的内容。群里这三项都是 `null`。账本关着时返回空状态：`enabled` 和 `busy_now` 为假，`summary` 为空串，三项外部信息为 `null`，`engagement` 为 `{}`。

**发送前认领，结束后报告**

- `claim({scope, ids, token})` 返回 `enabled`（账本是否打开）、`claimed`（可以发送的编号）和 `token`（这次认领的标识）。`ids` 是要认领的编号。`token` 可以省略，由账本生成。每次认领有效两分钟，到时没有报告结果就自动回到收件箱。
- `report_outcome({"scope": ..., "spoken": [编号], "engaged": [编号], "declined": [编号], "released": [编号], "token": 认领时的标识})` 报告发送结果，各结局字段都可以省略：

  | 字段 | 账本怎么处理 |
  |---|---|
  | `spoken` | 这次已经说过。把素材移出收件箱、结束认领，并记入说过的素材。来源再次提交同一件事时返回 `duplicate`。因为消息已经发出，所以这里不检查 `token` |
  | `engaged` | 说过以后，有人接着聊。每条素材只记一个结局，一天内没有报告就算没人接 |
  | `declined` | 说过以后，对方明确推开这件事。同样只记一个结局，要在一天内报告 |
  | `released` | 没有发出。只有 `token` 与这次认领一致时，才立刻放回收件箱 |

  不论账本开着还是关着，都会记录这些结果，并返回 `{"enabled", "spoken", "engaged", "declined", "released"}`。

**通知聊天**

- `chat.ledger_switched({"scope": ..., "on": 真或假})`：每次通过 `/companion on|off`（包括 Bot 管理员写了范围）或 `companion.switch` 设置开关后，本插件都会通知聊天。聊天马上开始或停止为这个会话记录节律，已经记下的内容不删除。聊天没安装、关闭、调用超时（5 秒）或出错，都不影响开关；调用过程中的错误记一条 INFO（`peer_unavailable`）。修改部署配置里的 `default_on` 后重启小青。聊天在定时检查时通过 `enabled_scopes` 读取生效的默认值。
- `chat.urgent_offer({"scope": ..., "offer_id": 编号})`：`companion.offer` 收下一条 `importance` 至少 0.9，或 `due_at` 在 30 分钟以内的素材后，另起一个任务通知聊天。已经过了 `due_at`、但还没过期的也算。聊天尽快检查这个会话，最终开不开口仍按它自己的规则。`offer` 不等通知完成，也不重试。聊天没安装、关闭、调用超时（5 秒）或出错时，素材仍会留在账本里，等聊天下一次定时检查；调用过程中的错误记一条 INFO（`peer_unavailable`）。

---

## 配置

在 `config/config.json` 里写 `plugins.xiaoqing_companion`：

```json
{
  "plugins": {
    "xiaoqing_companion": {
      "default_on": [
        "u-2-qq-gezdgnbvgy3tqoi"
      ],
      "max_inbox_offers": 30,
      "max_offers_per_source_per_day": 10
    }
  }
}
```

| 字段 | 默认 | 说明 |
|---|---|---|
| `default_on` | `[]` | 默认开着的账本（`u-2-qq-gezdg` / `g-2-qq-gq2tm`）。不在这里的默认关，自己设过开关的账本按自己设的。写错的范围会记一条 `config.default_on_invalid` 警告 |
| `max_inbox_offers` | `30` | 一本账还没说的素材最多几条（1–200），超出后怎么取舍见[两种上限](#两种上限) |
| `max_offers_per_source_per_day` | `10` | 同一来源最近 24 小时向一本账递交的素材上限，计入待说和已说条目（1–100） |

保存修改并重启小青后，新配置生效。数值超出范围时取最近的边界，类型错误时使用默认值。

仓库的示例配置把 `default_on` 设为 `[]`。照着示例安装后，不会主动私聊任何人。如果要默认打开某个人或群的账本，在本机的 `config/config.json` 中写入 `u-2-qq-gezdg` 或 `g-2-qq-gq2tm`。

---

## 数据

```text
data/xiaoqing_companion/
└── ledgers/<范围>.json   # 一本账：开关（设过才有）、收件箱、在途的认领、说过的素材；统计读时现算，不存
```

每次保存都使用 Core 的原子存储，`.bak` 与主文件是同一代。关着的账本不收素材，也不会因为有素材交来就创建文件。

读取文件时按下面的情况处理：

| 情况 | 账本怎么处理 |
|---|---|
| 主文件正常 | 使用主文件 |
| 主文件和备份都不存在 | 当成新账本，开关按 `default_on` |
| 主文件缺失但备份还在，或主文件损坏 | 用备份恢复其余内容（没有备份时从空账本开始），然后把 `"enabled": false` 存进文件，并记一条警告 `ledger_recovered_off` |
| 主文件缺失或损坏，现有备份也读不出来 | 恢复成空账本，同样保持关闭，不使用 `default_on` |

损坏包括读不懂文件，也包括 JSON 语法正确、但最外层不是对象，例如 `[]`。只影响出错的这一本账，其他账本照常读写。

> [!WARNING]
> 从备份恢复后，账本一定是关闭的，因为上一版写入的备份可能比主文件旧一代，这时无法确定最后一次设置的开关。这样，用户关掉的账本就不会被旧备份或 `default_on` 重新打开。确认后可以用 `/companion on` 再次打开。

有人使用 `/xc 重置` 时，Core 会调用 `plugin.json` 声明的 `forget(scope, context)`，删除这本账的主文件和备份。范围写错时抛出 `ValueError`。

---

## 测试

```powershell
python -m pytest tests/plugins/xiaoqing_companion tests/core/test_app_plugin_capabilities.py -q
```

这些用例检查私聊和群的隔离、开关权限、去重和来源数量限制，也检查认领、发送结果、认领到期、存储恢复，以及依赖不可用时的返回值。Pendo Web 的账本读写和每日简报怎样投递，分别由 [Web 用例](../../tests/plugins/pendo/test_pendo_web_xiaoqing.py)和[调度用例](../../tests/plugins/pendo/test_pendo_scheduled_runtime.py)检查。
