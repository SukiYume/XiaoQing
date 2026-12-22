# arXiv Filter

发送 `/arxiv`，插件会读取 `astro-ph/new` 当前发布的论文，再由本机上的兴趣模型挑出你可能感兴趣的论文。模型选中的论文标为 `positive`。有权使用 Codex 时，Codex 的 `astro-ph` 会话还会为它们写中文 Markdown 摘要。

工作日的定时任务会自动检查新列表，并推送到目标群。你也可以标记哪些论文相关、哪些不相关。插件会按每个人或群各自的反馈重新排序，为每个主动素材账本挑两篇，供小青以后主动聊天时使用。这一步不依赖群推送。

---

## 使用条件

- 群聊和私聊都能使用，`/arxiv` 不要求管理员权限。
- 筛选论文需要一个你信任的模型目录，放置方法见“模型资产”。
- 需要 Codex 摘要时，还要加载 `codex` 插件。手动发送 `/arxiv` 的人必须有权使用 `/codex`，也就是 Bot 管理员。没有权限或没有加载 `codex` 时，仍会返回论文列表，只是不会写摘要。摘要通过 `codex.enqueue_arxiv_summary` 服务提交。

在仓库根目录安装页面抓取和模型推理需要的依赖：

```bash
python -m pip install ".[arxiv-ml]"
```

这些依赖在 Manifest（插件的 `plugin.json`）中都是可选的，没有安装时插件仍会加载。缺少 `requests`、`bs4`、`pandas` 或 `numpy` 时，`/arxiv` 回复无法加载模型或依赖，并给出安装命令。缺少模型推理才用到的 `torch`、`transformers`、`sentence_transformers`、`joblib` 或 `sklearn` 时，回复 `操作失败：缺少依赖 <模块>，请联系管理员`。

---

## 命令

先发送 `/arxiv`。模型找到论文后，你会看到列表日期，以及每篇论文的标题、链接和分数。没有找到时，会显示“暂时没有发现感兴趣的论文”。

你可以把这些结果标为相关或不相关。例如，第二篇不感兴趣，就发送 `/arxiv feedback 2 不相关`。看到“记下了”，就表示反馈已经保存。

| 命令 | 功能 |
|---|---|
| `/arxiv` | 读取 arXiv 当前列表并筛选论文 |
| `/arxiv help` | 查看插件帮助 |
| `/arxiv feedback <序号\|arXiv 编号> <相关\|不相关>` | 标记一篇已经筛选出的论文 |

`/arxiv` 也可以写成 `/论文`，`help` 可以写成 `帮助`，`feedback` 可以写成 `反馈`。判断也可以写 `relevant` 或 `irrelevant`。`/help arxiv_filter` 列出子命令，`/help arxiv feedback` 显示反馈命令的用法和正确、错误示例，`/arxiv` 本身的示例用 `/help json arxiv_filter` 查看。

`/arxiv` 在命令目录中声明为查询（`read`）：它读取列表、筛选并回到当前会话，不改动任何人的反馈，当天再发一次得到同一份列表。`/arxiv feedback` 声明为写入（`write`）。小青 Agent 的定时任务到点、没有人在场时，`/arxiv` 直接执行；`/arxiv feedback` 在私聊里排的任务等你点头，群里排的任务不执行，规则见 [XiaoQing Agent 的定时任务](../xiaoqing_agent/README.md#定时任务)。

---

## 源列表与 Codex 摘要

回复会显示 arXiv 列表实际的发布日期，它可能与今天的日期不同。插件按这个日期缓存成功的筛选结果。进程按模型路径和配置复用已加载的模型。在原目录替换权重后，重启小青即可加载新模型。同一天、使用相同模型和插件配置再次筛选时，可以直接使用缓存，不同日期的结果不会混在一起。

可以写摘要时，论文列表会先发出，Codex 再在后台写摘要，完成后另发一条消息。源列表日期和处理后的论文链接集合都相同时，才算同一个摘要任务。什么时候重新发送、什么时候重新写，以及怎样设置会话、工作目录和方法文件（`config.plugins.codex.arxiv_summary`），见 [Codex 插件说明](../codex/README.md)的“arXiv 摘要会话”一节。

无法确认列表日期时，仍会返回论文列表，但不会请 Codex 写摘要。日志会记录原因。

---

## 论文反馈与主动素材

每次筛出论文且源列表日期确认时，插件把论文标题、编号和分数保存到 `data/arxiv_filter/candidates/<源列表日期>.json`。这里的顺序与你看到的列表相同。

### 记下你的反馈

`/arxiv feedback <序号|arXiv 编号> <相关|不相关>` 中的序号，按照最近一天的列表计算。你也可以填写 arXiv 编号或 arxiv.org 链接，插件会从最近到更早的日期里找这篇论文，没有筛选出来过的论文不能标记。

私聊中的反馈写入 `feedback/u-2-qq-gezdg.jsonl`，只影响这个人的推荐。群里的反馈写入 `feedback/g-2-qq-gq2tm.jsonl`，影响这个群的推荐。不同的人或群不会互相影响。

每条反馈会记录 arXiv 编号、标题、判断、时间和原话。你直接发送命令时，原话是命令参数。agent 替你操作时，原话来自 Core 交给插件的、你这次说过的话。同一篇标记多次时，以最后一次为准。

### 接收论文的账本

主动素材账本保存小青以后可以主动聊起的内容。定时检查成功筛出论文后，会把论文交给下面这些账本，关闭的账本不会保存：

- 这次推送的目标群。
- 给过论文反馈的人或群。
- 部署配置 `plugins.arxiv_filter.offer_scopes` 中的人或群，分别写成 `u-2-qq-gezdg` 或 `g-2-qq-gq2tm`。例如，某人不在推送群里，但模型根据他的笔记训练，就可以把他的范围写在这里。

### 两篇论文的选法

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

用 `/link` 把副账号绑定到主账号时，副账号已有的反馈算作已有数据，用 `--merge` 确认后，Core 通过 `owner_data` 声明的 `migrate_owner` 把它并入主账号的反馈文件。

> [!WARNING]
> 有人使用 `/xc reset` 时，Core 会通过 `plugin.json` 中的 `forget` 删除对应人或群的 `feedback/<范围>.jsonl`。删除后，这些反馈不再影响排序，也不能从插件中恢复。

---

## 定时任务

时间按 `config.timezone` 计算，默认是 `Asia/Shanghai`：

| 任务 ID | 时间（周一至周五） | 行为 |
|---|---|---|
| `check_10_00`、`check_10_30`、`check_11_00`、`check_11_30` | 10:00、10:30、11:00、11:30 | 检查列表是不是今天发布的。确认后，筛选并推送 |
| `check_afternoon` | 12:00 至 19:30，每半小时 | 同上 |
| `final_check_12_00` | 20:00 | 当天最后一次检查。仍没有更新时，发送可能稍后更新或今日停更的通知 |

六个任务都使用 Core 的 `broadcast` 模式，向目标群发送。每个任务的目标群写在部署配置 `config.plugins.arxiv_filter.schedules.<任务 ID>.group_ids`，没有填写时使用 `default_group_ids`。

每天的处理进度保存在 `data/arxiv_filter/update_status.json`。筛出论文后，插件先把素材交给账本，再推送列表：

| 当前情况 | 插件怎样处理 |
|---|---|
| 列表已送达或发送结果未知，要提交的账本都已答复 | 保存 `last_sent_date`，当天后续检查跳过 |
| 列表已送达或发送结果未知，还有账本没有答复 | 保存 `offers_pending_date` 和论文快照，后续检查只继续提交素材 |
| 列表没有送达 | 当天后续检查重新执行完整流程 |

“已答复”包括账本保存成功，也包括账本明确拒绝保存，例如账本已关闭或内容重复。没有安装或没有启用 `xiaoqing_companion` 时，没有账本要提交，这一步同样算已答复。当天已经存下待补快照而 `xiaoqing_companion` 暂时不可用时，这一轮检查什么也不做，快照保留到下一轮。

如果没有目标群，例如只使用私聊，插件不会推送列表。上一节的账本规则至少选出一个人或群时，定时检查仍会筛选论文并提交素材，再根据账本答复记录当天状态。此时不会请 Codex 写摘要，也不会发送停更通知。没有任何账本要接收素材时，直接跳过检查。

为了避免同一天重复推送，每次检查开始前都会先取得当天的发送权，重新提交素材时也一样。读取日期失败或任务取消时，发送权会释放。列表已是今天、但模型加载或运行失败时，这次检查把错误提示发到目标群，再释放发送权。释放后，后续检查继续处理同一天的列表。

---

## 插件配置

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
| `model` | `knn_path` | 按反馈排序时使用的 k-NN 模型目录，可以使用插件相对路径或绝对路径，随插件发布的值是 `best_model_knn` |
| `model` | `threshold` | 模型没有在 `training_config.json` 中设置 `optimal_threshold` 时，使用这个筛选阈值 |
| `model` | `batch_size` | 每批处理多少篇论文 |
| `model` | `max_len` | 每篇论文最多使用多少个 token，token 是模型处理文字的单位。模型目录的 `training_config.json` 写了 `max_len` 时，以它为准 |
| `arxiv` | `url` | arXiv 列表页 |
| `arxiv` | `proxy` | HTTP/HTTPS 代理。设置环境变量 `ARXIV_PROXY` 后，会使用环境变量中的地址 |
| `arxiv` | `use_ssl_verify` | 是否检查 TLS 证书。只有使用代理时，`false` 才会生效 |
| `arxiv` | `timeout` | 网络请求的超时秒数 |

> [!WARNING]
> 使用代理并把 `use_ssl_verify` 设为 `false`，会关闭 TLS 证书检查。别人可能冒充网站，替换传输内容。请尽量配置可信证书，并保持 `true`。

`config/config.json` 中的 `plugins.arxiv_filter` 用来设置额外的素材接收范围和关键词。`offer_scopes` 只应写在本机配置中，个人写 `u-2-qq-gezdg`，群写 `g-2-qq-gq2tm`。仓库中的示例配置使用空列表 `[]`。`offer_keywords` 可以省略，填写后会替换默认关键词表，用法见“论文反馈与主动素材”：

```json
{
  "plugins": {
    "arxiv_filter": {
      "offer_scopes": [
        "u-2-qq-gezdgnbvgy3tqoi"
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

## 模型资产

模型资产是运行模型需要的文件，例如权重、配置和 tokenizer。tokenizer 负责把文字切成模型能处理的 token。插件按下面的顺序选择模型目录：

1. 推理 CLI 的 `--model-path`
2. `ARXIV_MODEL_PATH`
3. `plugins/arxiv_filter/config.json` 的 `model.path`，随插件发布的值是 `best_model`

相对路径从 `plugins/arxiv_filter/` 算起。

模型可以放在仓库以外的位置。在启动 Bot 的环境中，用绝对路径指定：

```bash
export ARXIV_MODEL_PATH=/srv/xiaoqing-models/arxiv
```

从源码运行时，也可以使用 `plugins/arxiv_filter/best_model/`。用仓库的 `scripts/sync_to_remote.sh` 部署时，脚本要求本机 `best_model/` 里的 `config.json`、`model.safetensors`、`tokenizer.json`、`tokenizer_config.json` 和 `training_config.json` 都存在且不为空，缺任何一个都会停止。同步时整个 `best_model/` 目录随源码一起复制，文件按内容比较。

模型目录里的 `training_config.json` 决定怎样使用这个模型：`model_type`（缺省为 `transformers`）、`input_mode`（`title_only` 或 `title_abstract`，缺省 `title_abstract`）、`optimal_threshold` 和 `max_len`。插件可以使用三种模型：

| `model_type` | 需要的文件 | 输出 |
|---|---|---|
| `transformers` | Hugging Face 分类模型与 tokenizer | 论文属于 `positive` 的概率 |
| `knn` | `pos_embeddings.npy`、可选的 `neg_embeddings.npy`（embedding 是用于比较内容的向量）和 `meta.json`，编码器由 `meta.json` 的 `encoder_name` 指定 | 根据最相似的样本计算推荐分数 |
| `multi_interest` | `artifacts.joblib` 和它记录的编码器 | 逻辑回归算出的 `positive` 概率 |

> [!WARNING]
> 只使用来源可信的模型。加载 `artifacts.joblib` 可能执行其中的代码，部署前必须核对来源和文件哈希。

---

## 推理 CLI

你可以不启动 Bot，在仓库根目录直接测试模型：

```bash
python -m plugins.arxiv_filter.inference \
  --model-path /srv/xiaoqing-models/arxiv \
  --output predictions.csv
```

`--output` 默认是当前目录下的 `inference_output.csv`。命令会下载当前的 arXiv 列表，运行模型，把结果写入 CSV，并在终端显示论文总数、`positive` 数量和选中的论文。插件会先完整写好临时文件，再一次替换目标文件，不会留下只写了一半的 CSV。

目标文件已经存在时，默认会停止。确认可以替换后，再加上 `--force`。

> [!WARNING]
> `--force` 会替换已有的输出文件，原内容不会保留。请先核对 `--output` 的路径，并备份需要保留的内容。

只想检查模型能不能运行时，使用 `--test-positive`。它只处理一篇测试论文，不会下载列表或写入 CSV，并会显示模型类型、概率和判断结果。测试论文的标题和摘要可以用 `--test-title` 和 `--test-abstract` 替换。

`--threshold`、`--batch-size` 和 `--max-len` 临时覆盖这次运行的分类阈值、批大小和最大 token 数。

---

## 数据目录

```text
data/arxiv_filter/
├── update_status.json       # 调度投递状态：处理完的日期，或列表处理完、还要补递素材的日期
├── candidates/<日期>.json   # 当天筛出的论文和分数
└── feedback/<范围>.jsonl    # 一本账（u-2-qq-gezdg / g-2-qq-gq2tm）的论文反馈
```

模型文件在你配置的模型目录中，运行数据在 `data/arxiv_filter/`。两者要分别备份和部署。

---

## 训练模型

`train_model/` 里的脚本用来训练自己的模型。训练数据、缓存和模型产物都不入库。训练脚本没有命令行参数，超参数写在脚本开头的配置类里，要调整就直接改它。

### 准备数据

`train_model/data_prep/run_all.py` 依次运行三步，输出 `train_model/arxiv_papers_with_abstract.csv`。`--step 1`、`--step 2` 或 `--step 3` 只运行其中一步，中间文件放在 `train_model/data_prep/cache/`：

| 步骤 | 做什么 | 输出 |
|---|---|---|
| `step1_extract_positive_ids.py` | 扫描 `APOD_ROOT` 环境变量指向的笔记目录（运行前先设置它）里所有 `AstroPH-*.md` 笔记，把 `arxiv.org/abs` 或 `arxiv.org/pdf` 链接里的 arXiv 编号当作正样本，把 `## YYYY-MM-DD` 标题的最早和最晚日期当作日期范围。任何一份笔记读不出来都会停止，不发布缩减后的正样本 | `positive_ids.csv`、`date_range.json` |
| `step2_fetch_all_astro_ph.py` | 通过 arXiv API 按月抓取日期范围内的 astro-ph 论文，每次请求间隔 3 秒。一个请求最多尝试 5 次（含第一次），失败后依次等待 10、20、30、40 秒，5 次都失败时这个月停在断点，下次运行从断点续传 | `monthly/<YYMM>.json`，抓取中断时有 `monthly/<YYMM>.partial.json` 断点 |
| `step3_build_dataset.py` | 合并月度缓存，把正样本编号对应的论文标为 `label=1`，其余为 `0`。不在月度缓存里的正样本用 arXiv API 补取，摘要缓存在 `abstract_cache.json`。摘要不超过 10 个字符的记录会被丢掉，任何一个正样本缺失都会停止 | `arxiv_papers_with_abstract.csv`，列为 `arXiv ID`、`Title`、`Abstract`、`label` |

`step2` 请求 arXiv API 时使用自带的 User-Agent，设置可选的环境变量 `ARXIV_USER_AGENT` 可以换成你自己的。

每个月的缓存包含 `papers`、`query_range` 和 `completed`。`query_range` 是完整的查询时间范围，断点也保存同样的范围；`completed` 记录这个月是否已经全部抓取。已经过去的月份在 `query_range` 与当前日期范围一致且 `completed` 为真时直接使用缓存，当月每次运行都会重新抓取。修改 `date_range.json` 后，范围不一致的月份会重新抓取。`step3` 只合并范围一致、已经抓取完成的缓存，缺少完整结果时会要求你重新运行 `step2`。

### 训练

在仓库根目录运行脚本，例如 `python plugins/arxiv_filter/train_model/bert_model/arxiv_class.py`。`arxiv_class.py`、`knn_arxiv.py` 和 `multi_interest_arxiv.py` 在验证集上按 F-beta（`beta` 默认 2.0，偏向召回）选出阈值，其中 `knn_arxiv.py` 和 `multi_interest_arxiv.py` 选出的阈值低于下限时抬到下限，下限分别是 0.30 和 0.40。`arxiv_title_class.py` 按 argmax 判定，阈值固定为 0.5。阈值写进产物里的 `training_config.json`，字段是 `optimal_threshold`：

| 脚本 | 模型 | 默认输出目录 |
|---|---|---|
| `bert_model/arxiv_class.py` | 用标题加摘要微调 `bert-base-cased`，`max_len` 为 512 | `best_model/` |
| `bert_model/arxiv_title_class.py` | 只用标题微调 `bert-base-cased`，`max_len` 为 64 | `best_model_title/` |
| `interest_model/knn_arxiv.py` | k-NN 兴趣模型，用 `sentence-transformers/all-mpnet-base-v2` 编码，把正样本和部分负样本的 embedding 存成兴趣库。首次编码后把 embedding 缓存在输出目录的 `emb_cache/` | `best_model_knn/` |
| `interest_model/multi_interest_arxiv.py` | 多兴趣模型，用 KMeans 聚出兴趣中心，再用逻辑回归打分 | `best_model_interest/` |

训练新模型后，要让插件使用它，把 `config.json` 里的 `model.path` 改成对应目录名（`knn_arxiv.py` 训练结束时会打印这行配置）。`model.knn_path` 指向 k-NN 模型，用来按反馈重排论文，见“两篇论文的选法”。

---

## 代码结构

```text
plugins/arxiv_filter/
├── main.py                  # 命令、调度、递论文和 Codex 摘要服务调用
├── feedback.py              # 当天的候选与每本账的论文反馈
├── arxiv_today.py           # astro-ph/new 抓取
├── numerics.py              # 训练与推理共用的数值函数
├── utils.py                 # 插件配置与推理结果格式的公共工具
├── inference/
│   ├── runner.py            # 推理入口，按 model_type 分发后端
│   ├── shared.py            # 模型路径解析、参数构建等公共逻辑
│   ├── transformers_backend.py
│   ├── knn_backend.py
│   ├── rerank.py            # 按一本账的反馈做近邻重排
│   ├── multi_interest_backend.py
│   └── __main__.py          # 推理 CLI
├── train_model/
│   ├── bert_model/          # arxiv_class.py、arxiv_title_class.py 和共用的 training_utils.py
│   ├── interest_model/      # knn_arxiv.py、multi_interest_arxiv.py 和共用的 training_utils.py
│   ├── data_prep/           # 训练数据准备（step1～step3、run_all.py、utils.py）
│   └── training_common.py   # 所有训练脚本共用的函数
├── config.json              # 插件配置
├── best_model/              # 默认模型资产（不入库）
└── best_model_*/            # 各训练脚本的输出目录（不入库）
```

---

## 排障

1. 发送 `/arxiv`，查看列表日期和选出的论文。提示无法加载模型或依赖时，先按“使用条件”安装依赖。
2. 用推理 CLI 的 `--test-positive` 检查模型能否加载。
3. 如果模型不能运行，核对模型路径、`training_config.json`、权重和 tokenizer。
4. 有论文列表但没有摘要时，Bot 管理员可以用 `/codex status astro-ph` 查看任务。
5. 需要进一步排查时，查看日志。`update_date.found` 显示已经取到源列表日期，`inference.params` 显示使用的模型类型，Codex 插件的 `summary.queued` 显示摘要任务编号。

---

## 开发验证

```bash
python -m pytest -q tests/plugins/arxiv_filter/
python -m ruff check plugins/arxiv_filter
```
