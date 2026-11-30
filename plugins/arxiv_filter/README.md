# 📡 arXiv Filter

发送 `/arxiv`，插件会读取 `astro-ph/new` 当前发布的论文，再由本机上的兴趣模型挑出你可能感兴趣的论文。模型选中的论文标为 `positive`。有权使用 Codex 时，Codex 的 `astro-ph` 会话还会为它们写中文 Markdown 摘要。

工作日的定时任务会自动检查新列表，并推送到目标群。你也可以标记哪些论文相关、哪些不相关。插件会按每个人或群各自的反馈重新排序，为每个主动素材账本挑两篇，供小青以后主动聊天时使用。这一步不依赖群推送。

---

## 🔐 使用条件

- 群聊和私聊都能使用，`/arxiv` 不要求管理员权限。
- 筛选论文需要一个你信任的模型目录，放置方法见“模型资产”。
- 需要 Codex 摘要时，还要加载 `codex` 插件。手动发送 `/arxiv` 的人必须有权使用 `/codex`，也就是 Bot 管理员。没有权限或没有加载 `codex` 时，仍会返回论文列表，只是不会写摘要。摘要通过 `codex.enqueue_arxiv_summary` 服务提交。

在仓库根目录安装页面抓取和模型推理需要的依赖：

```bash
python -m pip install ".[arxiv-ml]"
```

这些依赖（`requests`、`bs4`、`torch` 等）在 Manifest（插件的 `plugin.json`）中都是可选的。没有安装时，插件仍会加载，但 `/arxiv` 会提示无法加载依赖，并给出安装命令。

---

## ⌨️ 命令

先发送 `/arxiv`。模型找到论文后，你会看到列表日期，以及每篇论文的标题、链接和分数。没有找到时，会显示“暂时没有发现感兴趣的论文”。

你可以把这些结果标为相关或不相关。例如，第二篇不感兴趣，就发送 `/arxiv feedback 2 不相关`。看到“记下了”，就表示反馈已经保存。

| 命令 | 功能 |
|---|---|
| `/arxiv` | 读取 arXiv 当前列表并筛选论文 |
| `/arxiv help` | 查看插件帮助 |
| `/arxiv feedback <序号\|arXiv 编号> <相关\|不相关>` | 标记一篇已经筛选出的论文 |

`/arxiv` 也可以写成 `/论文`，`feedback` 也可以写成 `反馈`。完整参数和错误示例可以用 `/help arxiv_filter` 查看。

---

## 📌 源列表与 Codex 摘要

回复会显示 arXiv 列表实际的发布日期，它可能与今天的日期不同。插件按这个日期缓存成功的筛选结果。同一天、使用相同模型和插件配置再次筛选时，可以直接使用缓存，不同日期的结果不会混在一起。

可以写摘要时，论文列表会先发出，Codex 再在后台写摘要，完成后另发一条消息。源列表日期和处理后的论文链接集合都相同时，才算同一个摘要任务。什么时候重新发送、什么时候重新写，以及怎样设置会话、工作目录和方法文件（`config.plugins.codex.arxiv_summary`），见 [Codex 插件说明](../codex/README.md)的“arXiv 摘要会话”一节。

无法确认列表日期时，仍会返回论文列表，但不会请 Codex 写摘要。日志会记录原因。

---

## 💬 论文反馈与主动素材

每次筛出论文且源列表日期确认时，插件把论文标题、编号和分数保存到 `data/arxiv_filter/candidates/<源列表日期>.json`。这里的顺序与你看到的列表相同。

### 记下你的反馈

`/arxiv feedback <序号|arXiv 编号> <相关|不相关>` 中的序号，按照最近一天的列表计算。你也可以填写以前筛选出的论文编号或链接，没有筛选出来的论文不能标记。

私聊中的反馈写入 `feedback/u<QQ号>.jsonl`，只影响这个人的推荐。群里的反馈写入 `feedback/g<群号>.jsonl`，影响这个群的推荐。不同的人或群不会互相影响。

每条反馈会记录 arXiv 编号、标题、判断、时间和原话。你直接发送命令时，原话是命令参数。agent 替你操作时，原话来自 Core 交给插件的、你这次说过的话。同一篇标记多次时，以最后一次为准。

### 哪些账本会收到论文

主动素材账本保存小青以后可以主动聊起的内容。定时检查成功筛出论文后，会把论文交给下面这些账本，关闭的账本不会保存：

- 这次推送的目标群。
- 给过论文反馈的人或群。
- 部署配置 `plugins.arxiv_filter.offer_scopes` 中的人或群，分别写成 `u<QQ号>` 或 `g<群号>`。例如，某人不在推送群里，但模型根据他的笔记训练，就可以把他的范围写在这里。

### 怎样选出两篇

没有反馈时，按模型分数从高到低排序。有反馈时，插件会比较论文标题的含义，按下面两步调整分数：

1. 每篇论文加上它与这本账里最相似的“相关”论文的相似度。
2. 再减去它与最相似的“不相关”论文的相似度。

插件使用 `model.knn_path` 指向的 k-NN 模型，把标题转换成用于比较的句向量。每本账只使用自己的反馈，不会改变其他账本的排序。缺少可选推理依赖，或找不到这个模型目录时，有反馈的账本也按原分数排序，并记录一条 `offer.rerank_failed` 警告。

排好后，每本账最多收到前两篇，每篇都保存下面的信息：

| 字段 | 值 |
|---|---|
| `kind` | `paper` |
| `title` | 论文标题，最多 200 字 |
| `dedupe_key` | arXiv 编号。再次提交同一篇时，账本可以避免重复保存 |
| `detail` | 源列表日期、完整标题和链接 |
| `source_ref` | arXiv 摘要页链接 |
| `tags` | 先放领域 `astro-ph`，再放标题里出现的关键词，总共最多 5 个标签 |
| `expires_at` | 提交 3 天后 |

### 标题关键词

关键词按完整单词匹配，不分大小写，词尾多一个 s 也能匹配。例如，`white dwarf` 可以匹配 `white dwarfs`。标签按照关键词表中的顺序选择。

默认关键词表包含 `fast radio burst`、`frb`、`pulsar`、`magnetar`、`neutron star`、`white dwarf`、`black hole`、`gravitational wave`、`gamma-ray burst`、`supernova`、`kilonova`、`transient`、`exoplanet`、`galaxy`、`quasar`、`agn`、`cosmology`、`dark matter`、`star formation`、`machine learning`。

部署配置 `plugins.arxiv_filter.offer_keywords` 会替换整份默认关键词表，超过 24 字的关键词不会使用。

### 部分账本暂时没有响应

如果列表已经发送，但当天还有账本没有答复，投递状态会同时保存日期和筛选出的论文快照。之后的定时检查直接用这份快照重试，不会重新发送论文列表。账本恢复后就能继续保存。已经保存过的论文按 arXiv 编号去重。

用户反馈命令仍使用 `candidates/<日期>.json`，不会读取这份快照。没有安装账本时，论文列表仍会正常推送。

### 查看和清除反馈

`/companion status` 会显示当前聊天标记了几篇相关、几篇不相关。插件通过 `arxiv.feedback` 服务提供这两个数量，只有 `xiaoqing_companion` 能调用。它只统计当前用户主体所在的范围，也就是当前私聊的人或当前群。

> [!WARNING]
> 有人使用 `/xc 重置` 时，Core 会通过 `plugin.json` 中的 `forget` 删除对应人或群的 `feedback/<范围>.jsonl`。删除后，以前的反馈不再影响排序，也不能从插件中恢复。

---

## ⏰ 定时任务

时间按 `config.timezone` 计算，默认是 `Asia/Shanghai`：

| 时间 | 行为 |
|---|---|
| 工作日 10:00 至 19:30 每半小时 | 检查列表是不是今天发布的。确认后，筛选并推送 |
| 工作日 20:00 | 当天最后一次检查。仍没有更新时，发送可能稍后更新或今日停更的通知 |

六个任务都使用 Core 的 `broadcast` 模式，向目标群发送。每个任务的目标群写在部署配置 `config.plugins.arxiv_filter.schedules.<任务 ID>.group_ids`，没有填写时使用 `default_group_ids`。

每天的处理进度保存在 `data/arxiv_filter/update_status.json`。筛出论文后，插件先把素材交给账本，再推送列表：

| 当前情况 | 插件怎样处理 |
|---|---|
| 列表已送达或发送结果未知，要提交的账本都已答复 | 保存 `last_sent_date`，当天后续检查跳过 |
| 列表已送达或发送结果未知，还有账本没有答复 | 保存 `offers_pending_date` 和论文快照，后续检查只继续提交素材 |
| 列表没有送达 | 当天后续检查重新执行完整流程 |

“已答复”包括账本保存成功，也包括账本明确拒绝保存，例如账本已关闭或内容重复。

如果没有目标群，例如只使用私聊，插件不会推送列表。上一节的账本规则至少选出一个人或群时，定时检查仍会筛选论文并提交素材，再根据账本答复记录当天状态。此时不会请 Codex 写摘要，也不会发送停更通知。没有任何账本要接收素材时，直接跳过检查。

为了避免同一天重复推送，每次检查开始前都会先取得当天的发送权，重新提交素材时也一样。读取日期失败、模型运行失败或任务取消时，发送权会释放，后续检查可以继续处理同一天的列表。

---

## ⚙️ 插件配置

模型和下载设置在 `plugins/arxiv_filter/config.json`：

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
| `model` | `path` | 筛选模型目录，可以使用插件相对路径或绝对路径 |
| `model` | `knn_path` | 按反馈排序时使用的 k-NN 模型目录，可以使用插件相对路径或绝对路径，默认 `best_model_knn` |
| `model` | `threshold` | 模型没有在 `training_config.json` 中设置 `optimal_threshold` 时，使用这个筛选阈值 |
| `model` | `batch_size` | 每批处理多少篇论文 |
| `model` | `max_len` | 每篇论文最多使用多少个 token，token 是模型处理文字的单位 |
| `arxiv` | `url` | arXiv 列表页 |
| `arxiv` | `proxy` | HTTP/HTTPS 代理。设置环境变量 `ARXIV_PROXY` 后，会使用环境变量中的地址 |
| `arxiv` | `use_ssl_verify` | 是否检查 TLS 证书。只有使用代理时，`false` 才会生效 |
| `arxiv` | `timeout` | 网络请求的超时秒数 |

> [!WARNING]
> 使用代理并把 `use_ssl_verify` 设为 `false`，会关闭 TLS 证书检查。别人可能冒充网站，替换传输内容。请尽量改为配置可信证书，并保持 `true`。

`config/config.json` 中的 `plugins.arxiv_filter` 用来设置额外的素材接收范围和关键词。`offer_scopes` 只应写在本机配置中，个人写 `u<QQ号>`，群写 `g<群号>`。仓库中的示例配置使用空列表 `[]`。`offer_keywords` 可以省略，填写后会替换默认关键词表，用法见“论文反馈与主动素材”：

```json
{
  "plugins": {
    "arxiv_filter": {
      "offer_scopes": [
        "u123456789"
      ],
      "offer_keywords": [
        "pulsar",
        "magnetar"
      ]
    }
  }
}
```

---

## 💾 模型资产

模型资产是运行模型需要的文件，例如权重、配置和 tokenizer。tokenizer 负责把文字切成模型能处理的 token。插件按下面的顺序选择模型目录：

1. 推理 CLI 的 `--model-path`
2. `ARXIV_MODEL_PATH`
3. `plugins/arxiv_filter/config.json` 的 `model.path`
4. 以上都没有时，使用 `plugins/arxiv_filter/best_model/`

模型可以放在仓库以外的位置。在启动 Bot 的环境中，用绝对路径指定：

```bash
export ARXIV_MODEL_PATH=/srv/xiaoqing-models/arxiv
```

从源码运行时，也可以使用 `plugins/arxiv_filter/best_model/`。用仓库的 `scripts/sync_to_remote.sh` 部署时，这个目录会一起同步。脚本会在同步前后检查配置、权重、tokenizer 和 SHA-256，确认文件完整一致。

插件可以使用三种模型：

| `model_type` | 需要的文件 | 输出 |
|---|---|---|
| `transformers` | Hugging Face 分类模型与 tokenizer | 论文属于 `positive` 的概率 |
| `knn` | 编码器、正负样本的 embedding（用于比较内容的向量）与 `meta.json` | 根据最相似的样本计算推荐分数 |
| `multi_interest` | 编码器与 `artifacts.joblib` | 逻辑回归算出的 `positive` 概率 |

> [!WARNING]
> 只使用来源可信的模型。加载 `artifacts.joblib` 可能执行其中的代码，部署前必须核对来源和文件哈希。

---

## 🧠 推理 CLI

你可以不启动 Bot，在仓库根目录直接测试模型：

```bash
python -m plugins.arxiv_filter.inference \
  --model-path /srv/xiaoqing-models/arxiv \
  --output predictions.csv
```

命令会下载当前的 arXiv 列表，运行模型，把结果写入 `predictions.csv`，并在终端显示论文总数、`positive` 数量和选中的论文。插件会先完整写好临时文件，再一次替换目标文件，不会留下只写了一半的 CSV。

目标文件已经存在时，默认会停止。确认可以替换后，再加上 `--force`。

> [!WARNING]
> `--force` 会替换已有的输出文件，原内容不会保留。请先核对 `--output` 的路径，并备份需要保留的内容。

只想检查模型能不能运行时，使用 `--test-positive`。它只处理一篇测试论文，不会下载列表或写入 CSV，并会显示模型类型、概率和判断结果。

---

## 💾 数据目录

```text
data/arxiv_filter/
├── update_status.json       # 调度投递状态：处理完的日期，或列表处理完、还要补递素材的日期
├── claim-<日期>             # 当天定时推送的占用标记，超过 1 小时视为遗留
├── candidates/<日期>.json   # 当天筛出的论文和分数
└── feedback/<范围>.jsonl    # 一本账（u<QQ号> / g<群号>）的论文反馈
```

模型文件在你配置的模型目录中，运行数据在 `data/arxiv_filter/`。两者要分别备份和部署。

---

## 🏋️ 训练数据准备

需要训练自己的模型时，使用 `train_model/data_prep/` 准备数据。它把每个月的结果保存在缓存中：

- `papers` 保存论文。
- `query_range` 保存完整的查询时间范围，断点也会保存同样的范围。
- `completed` 记录这个月是否已经全部抓取。

修改 `date_range.json` 后，范围不一致的月份会重新抓取。`step3` 只合并查询范围与当前设置一致、已经抓取完成的缓存。发现缺少完整结果时，会要求你重新运行 `step2`。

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

1. 发送 `/arxiv`，查看列表日期和选出的论文。提示无法加载模型或依赖时，先按“使用条件”安装依赖。
2. 用推理 CLI 的 `--test-positive` 检查模型能否加载。
3. 如果模型不能运行，核对模型路径、`training_config.json`、权重和 tokenizer。
4. 有论文列表但没有摘要时，Bot 管理员可以用 `/codex status astro-ph` 查看任务。
5. 需要进一步排查时，查看日志。`update_date.found` 和 `update_check.*` 显示源列表日期，`inference.params` 显示使用的模型类型，Codex 插件的 `summary.queued` 显示摘要任务编号。

---

## ✅ 开发验证

```bash
python -m pytest tests/plugins/arxiv_filter/test_arxiv_filter.py tests/plugins/arxiv_filter/test_arxiv_model_path.py -q
python -m ruff check plugins/arxiv_filter
```
