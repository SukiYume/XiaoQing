# Example Source

你在私聊里发送 `/relay send 123456789 明天组会改到十点`，就可以托小青给那个人带话。收件人随时可以用 `/relay list` 查看；如果他的主动素材账本开着，小青也会找机会告诉他。

这个示例插件默认关闭，供你学习怎样让一个新插件接入小青。它演示三件事：把素材交给账本，说明每条命令会读取还是改变数据，以及在用户重置时删除对应的数据。完整步骤见[接入一个新来源](../../docs/03-plugin-development.md#接入一个新来源)。

---

## 打开

1. 将 [plugin.json](plugin.json) 的 `enabled` 设为 `true`。
2. 重启小青以加载插件。
3. 在私聊里用 `/relay send` 留一句话，再让收件人发送 `/relay list` 查看。

`/relay send` 先保存便条，再把它交给收件人的账本。账本关着、不可用或没有收下时，便条仍然保留，收件人可以用 `/relay list` 查看。

---

## 命令

| 用法 | `effect` | 说明 |
|---|---|---|
| `/relay send <用户标识> <内容>` | `send` | 保存这句话（至多 500 字，超出的部分截掉），再交给对方的账本，素材种类是 `relay.note`。账本收下后，小青会在和他私聊时找机会说；没有收下时只保留便条。`<用户标识>` 是对方在当前通道的账号编号，可以带前缀 `@`，不能以 0 开头 |
| `/relay list` | `read` | 查看别人托小青带给你的话 |

顶层命令也可以写成 `/带话`，只在私聊里使用。

通过 agent 的定时任务使用这两条命令时，`list` 可以直接执行。没有人在场时，`send` 不执行，先记成待批准项，等任务发起人同意或拒绝。批准流程由 agent 负责，见 [agent 的定时任务](../xiaoqing_agent/README.md#定时任务)。

---

## 数据

```text
data/example_source/
└── notes/<私聊范围>.json   # 带给这个人的话：编号、谁托的、内容、时刻
```

有人在自己的私聊中使用 `/xc reset` 时，Core 会调用 `plugin.json` 声明的 `forget(scope, context)`，删除别人带给他的话。用 `/link` 把副账号绑定到主账号时，Core 通过 `owner_data` 声明的 `migrate_owner`，把带给副账号的话用 `--merge` 并入主账号的信箱。

---

## 测试

```powershell
python -m pytest tests/plugins/example_source -q
```

测试会检查：便条能否进入对方账本；对方账本关着时，是否仍会保存便条；忘掉一个人时，是否删除对应数据；没人在场时，`send` 是否会停下来等待批准。
