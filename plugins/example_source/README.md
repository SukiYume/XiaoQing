# 🧪 Example Source

Example Source 是接入约定的示例来源插件：托小青给另一个人带一句话。它照 [接入一个新来源](../../docs/03-plugin-development.md#接入一个新来源) 的三件事写成，companion、聊天和 agent 的代码都没有为它改过。随仓库发行，默认不加载。

---

## 🚀 打开

把 `plugins/example_source/plugin.json` 的 `"enabled": false` 改成 `true`，发 `/reload`。它用到 `xiaoqing_companion`（递话）和 `xiaoqing_agent`（没人在场时先问），这两个不在时命令照常，只是话递不出去。

---

## 🔧 命令

| 用法 | `effect` | 说明 |
|---|---|---|
| `/relay send <QQ号> <内容>` | `send` | 把这句话递进对方的主动素材账本（种类 `relay.note`），小青和他私聊时找机会说；对方的账本关着时只记下 |
| `/relay list` | `read` | 别人托她带给你的话 |

顶层命令也可以写成 `/带话`，只在私聊里用。没人在场的定时任务里，`send` 不执行，记成待批准项等主人点头；`list` 照常执行。

---

## 📁 数据

```text
data/example_source/
└── notes/u<QQ号>.json   # 带给这个人的话：编号、谁托的、内容、时刻
```

`plugin.json` 声明了 `forget`：有人 `/xc 重置` 自己的私聊时，Core 调用 `forget(scope, context)` 删掉带给他的话。

---

## 🧪 测试

```powershell
python -m pytest tests/plugins/example_source -q
```

覆盖递出的话进对方的账本、对方账本关着时只记下、忘掉一个人时删掉他的数据，以及没人在场时 `send` 停在待批准项。
