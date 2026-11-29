# 📡 arXiv Filter

arXiv Filter 获取 `astro-ph/new` 源列表，使用本地兴趣模型筛选论文，发送推荐列表，并将 positive 论文交给 Codex `astro-ph` 会话生成中文 Markdown 摘要。每天定时检查筛出论文之后（没有推送群的部署也一样），当天的论文还递进 `xiaoqing_companion` 的主动素材账本：每个人、每个群按自己的论文反馈重排，各递排在最前的两篇。

---

## 🔐 使用条件

- 命令支持群聊与私聊。
- 页面抓取与本地推理依赖（`requests`、`bs4`、`torch` 等）在 Manifest 中均为可选依赖：缺失时插件仍会加载，`/arxiv` 返回无法加载依赖的提示和安装命令。
- 完整推理需要可信模型目录。
- Codex 摘要需要已加载 `codex` 插件和 `codex.enqueue_arxiv_summary` 服务。

安装页面抓取与本地推理依赖：

```bash
python -m pip install ".[arxiv-ml]"
```

---

## ⌨️ 命令

| 命令 | 功能 |
|---|---|
| `/arxiv` | 获取源站当前列表并执行筛选 |
| `/arxiv help` | 插件帮助 |
| `/arxiv feedback <序号\|arXiv 编号> <相关\|不相关>` | 给筛出的一篇论文记反馈 |

别名为 `/论文`，`feedback` 的别名为 `反馈`。完整参数与错误样例可通过 `/help arxiv_filter` 查看。

---

## 📌 源列表与 Codex 摘要

回复显示 arXiv 源站列表的实际发布日期。推理缓存按源日期隔离。

论文列表与摘要使用独立消息链路：列表先发送，Codex 在后台完成摘要并单独回传。摘要任务以“源列表日期 + 规范化论文链接集合”为身份。任务的复用与重建规则，以及摘要会话、工作目录和方法文件的配置（`config.plugins.codex.arxiv_summary`），见 [Codex 插件说明](../codex/README.md)的“arXiv 摘要会话”一节。

无法确认源列表日期时，论文列表照常返回，但不提交 Codex 摘要任务，日志记录原因。

---

## 💬 论文反馈与主动素材

每次筛选成功且源列表日期确认时，当天筛出的论文和分数写进 `data/arxiv_filter/candidates/<源列表日期>.json`，顺序就是列表里的序号。

`/arxiv feedback <序号|arXiv 编号> <相关|不相关>` 给其中一篇记反馈：序号按最近一天的列表数，也可以写 arXiv 编号或链接，只认筛出过的论文。私聊里记在这个人的 `feedback/u<QQ号>.jsonl`，群里记在这个群的 `feedback/g<群号>.jsonl`，每行有 arXiv 编号、标题、判断、时刻和原话；原话是发起人这次说的话（agent 代办时由 Core 交来），自己发命令时是命令参数。同一篇说过几次时按最后一次。

定时检查成功筛出论文之后，论文递进下面这些账本（账本关着的不收）：

- 这次推送的目标群；
- 给过论文反馈的人或群；
- 部署配置 `plugins.arxiv_filter.offer_scopes` 里写的范围（`u<QQ号>` / `g<群号>`），比如不在推送群里、但模型是照他的笔记训练的那个人。

每本账按原分数从高到低排，有反馈的再做一次近邻重排：每篇的分数加上它和这本账标为相关的最近一篇的相似度，减去和标为不相关的最近一篇的相似度，句向量用 `model.knn_path` 指向的 k-NN 模型的编码器。一本账的反馈只改变它自己的排序。排在最前的两篇各递一条：

| 字段 | 值 |
|---|---|
| `kind` | `paper` |
| `title` | 论文标题（账本至多 200 字） |
| `dedupe_key` | arXiv 编号：重跑的定时检查再递同一篇时账本认得出来 |
| `detail` | 源列表日期、完整标题和链接 |
| `source_ref` | arXiv 摘要页链接 |
| `tags` | 领域 `astro-ph`，后面是标题里出现的关键词，至多 5 个 |
| `expires_at` | 递出后 3 天 |

关键词按整词匹配，不分大小写，词尾多一个 s 也算（`white dwarf` 认得 `white dwarfs`），按关键词表的顺序取。默认的关键词表是 `fast radio burst`、`frb`、`pulsar`、`magnetar`、`neutron star`、`white dwarf`、`black hole`、`gravitational wave`、`gamma-ray burst`、`supernova`、`kilonova`、`transient`、`exoplanet`、`galaxy`、`quasar`、`agn`、`cosmology`、`dark matter`、`star formation`、`machine learning`；部署配置 `plugins.arxiv_filter.offer_keywords` 写了就换成它，超过 24 字的关键词不用。

缺少可选推理依赖或 k-NN 模型目录时这本账按原分数，记一条 `offer.rerank_failed` 警告。

广播送达后，当天仍有账本待补递时，投递状态同时保存日期和筛选出的论文快照。之后的定时检查从快照补递，已经收到的账本按 arXiv 编号去重。账本恢复后可继续补齐。用户反馈命令单独使用 `candidates/<日期>.json`。未安装账本的部署照常广播。

服务 `arxiv.feedback`（只给 `xiaoqing_companion`）把调用方的用户主体所在范围记了几篇相关、几篇不相关交给 `/companion status`。有人 `/xc 重置` 时，Core 经 `plugin.json` 里的 `forget` 删掉这个范围的 `feedback/<范围>.jsonl`。

---

## ⏰ 定时任务

时间按 `config.timezone`（默认 `Asia/Shanghai`）计。

| 时间 | 行为 |
|---|---|
| 工作日 10:00 至 19:30 每半小时 | 检查源站列表日期，发现当日列表后筛选并推送 |
| 工作日 20:00 | 最终检查与源站状态通知 |

`data/arxiv_filter/update_status.json` 记录每日投递状态。六个任务采用 Core `broadcast` 模式，目标群来自部署配置 `config.plugins.arxiv_filter.schedules.<任务 ID>.group_ids`，没写时使用 `default_group_ids`。

筛出论文之后先递素材，再推送列表。列表送达（或结果未知）时：要递的账本都答复了，状态记 `last_sent_date`，当天之后的定时检查跳过；还有没答复的，状态记 `offers_pending_date`，之后的定时检查只补递（见上一节）。列表没送达时当天整个重跑。

没有目标群的部署（只用私聊）不推送列表：上一节列出的账本里至少有一本时，定时检查照常筛选、递素材，递完就按答复记下当天，不提交 Codex 摘要，也不发停更通知；一本也没有时定时检查直接跳过。

定时检查开始发送前会先占用当天的发送权，补递也一样。检查中途因日期读取失败、推理失败或任务取消而结束时，占用会被释放，后续定时检查可以继续处理同一天的列表。

---

## ⚙️ 插件配置

`plugins/arxiv_filter/config.json`：

```json
{
  "model": {
    "path": "best_model",
    "knn_path": "best_model_knn",
    "threshold": 0.3826,
    "batch_size": 256,
    "max_len": 512
  },
  "arxiv": {
    "url": "https://arxiv.org/list/astro-ph/new",
    "proxy": null,
    "use_ssl_verify": true,
    "timeout": 30
  }
}
```

| 分组 | 字段 | 说明 |
|---|---|---|
| `model` | `path` | 插件相对路径或绝对模型目录 |
| `model` | `knn_path` | 论文反馈近邻重排用的 k-NN 模型目录（插件相对路径或绝对路径），默认 `best_model_knn` |
| `model` | `threshold` | 模型配置缺省阈值的后备值 |
| `model` | `batch_size` | 推理批大小 |
| `model` | `max_len` | 最大 token 长度 |
| `arxiv` | `url` | arXiv 列表页 |
| `arxiv` | `proxy` | HTTP/HTTPS 代理 |
| `arxiv` | `use_ssl_verify` | TLS 证书校验开关 |
| `arxiv` | `timeout` | 请求秒数预算 |

`ARXIV_PROXY` 可提供代理地址。

部署配置 `config/config.json` 的 `plugins.arxiv_filter.offer_scopes` 列出还要递论文的账本，只写在本机配置里；仓库里的示例配置留空 `[]`，要递时写成 `u<QQ号>`（一个人）或 `g<群号>`（一个群）。`offer_keywords` 换掉递论文时写进 `tags` 的默认关键词表（见“论文反馈与主动素材”），可以省略：

```json
"arxiv_filter": {"offer_scopes": ["u123456789"], "offer_keywords": ["pulsar", "magnetar"]}
```

---

## 💾 模型资产

模型路径优先级：

1. 推理 CLI 的 `--model-path`
2. `ARXIV_MODEL_PATH`
3. `plugins/arxiv_filter/config.json` 的 `model.path`
4. 以上都没有时为 `plugins/arxiv_filter/best_model/`

模型目录可放在仓库之外，用绝对路径指定：

```bash
export ARXIV_MODEL_PATH=/srv/xiaoqing-models/arxiv
```

源码部署也可使用 `plugins/arxiv_filter/best_model/`。使用仓库的同步脚本 `scripts/sync_to_remote.sh` 部署时，该目录会随发布一并同步，并在同步前后校验配置、权重、tokenizer 与 SHA-256。

支持的后端：

| `model_type` | 运行资产 | 输出 |
|---|---|---|
| `transformers` | Hugging Face 分类模型与 tokenizer | 正类概率 |
| `knn` | 编码器、正负样本 embedding 与 `meta.json` | k 近邻推荐分数 |
| `multi_interest` | 编码器与 `artifacts.joblib` | 逻辑回归正类概率 |

模型目录来自可信来源。`artifacts.joblib` 属于可执行序列化资产，部署时应复核来源与哈希。

---

## 🧠 推理 CLI

```bash
python -m plugins.arxiv_filter.inference \
  --model-path /srv/xiaoqing-models/arxiv \
  --output predictions.csv
```

CLI 拉取当天的 arXiv 列表并推理。输出 CSV 使用原子写入。目标文件替换通过 `--force` 显式授权。单篇冒烟可使用 `--test-positive`。

---

## 💾 数据目录

```text
data/arxiv_filter/
├── update_status.json       # 调度投递状态：处理完的日期，或列表处理完、还要补递素材的日期
├── claim-<日期>             # 当天定时推送的占用标记，超过 1 小时视为遗留
├── candidates/<日期>.json   # 当天筛出的论文和分数
└── feedback/<范围>.jsonl    # 一本账（u<QQ号> / g<群号>）的论文反馈
```

模型资产位于配置路径，运行状态位于插件数据目录，两类文件采用独立备份与部署流程。

---

## 🏋️ 训练数据准备

`train_model/data_prep/` 的月度缓存保存 `papers`、完整 `query_range` 和 `completed`，断点也绑定相同查询范围。修改 `date_range.json` 后，范围不匹配的月份会重新抓取。`step3` 只合并当前范围内已完成且身份匹配的缓存。

---

## 🛠️ 代码结构

```text
plugins/arxiv_filter/
├── main.py                  # 命令、调度与递论文
├── feedback.py              # 当天的候选与每本账的论文反馈
├── codex_summary.py         # Codex 服务调用
├── arxiv_today.py           # astro-ph/new 抓取
├── numerics.py              # 训练与推理共用的数值函数
├── utils.py                 # 插件配置与推理结果格式的公共工具
├── inference/
│   ├── runner.py            # 推理入口，按 model_type 分发后端
│   ├── shared.py            # 模型路径解析、参数构建等公共逻辑
│   ├── transformers_backend.py
│   ├── knn_backend.py
│   ├── rerank.py            # 按一本账的反馈做近邻重排
│   └── multi_interest_backend.py
├── train_model/
│   ├── bert_model/          # transformers 分类模型训练
│   ├── interest_model/      # k-NN 与多兴趣模型训练
│   ├── data_prep/           # 训练数据准备（step1～step3、run_all.py）
│   └── training_common.py   # 训练共用函数
├── config.json              # 插件配置
├── best_model/              # 默认模型资产（不入库）
└── best_model_*/            # 各训练脚本的输出目录（不入库）
```

---

## 🩺 排障

1. 使用 `/arxiv` 检查源列表日期和论文数量。
2. 使用推理 CLI 的 `--test-positive` 检查模型加载。
3. 核对模型路径、`training_config.json`、权重和 tokenizer。
4. 通过 `/codex status astro-ph` 查看摘要任务。
5. 查看日志：`update_date.found` 与 `update_check.*` 带源列表日期，`inference.params` 带模型后端，Codex 插件的 `summary.queued` 带摘要任务号。

---

## ✅ 开发验证

```bash
python -m pytest tests/plugins/arxiv_filter/test_arxiv_filter.py tests/plugins/arxiv_filter/test_arxiv_model_path.py -q
python -m ruff check plugins/arxiv_filter
```
