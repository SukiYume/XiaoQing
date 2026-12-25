# ADS Paper

`/paper` 用 [SciX（原 NASA ADS）](https://scixplorer.org/) 帮你查天文文献。群聊和私聊都可以查论文、摘要、引用、统计和相关工作。

在私聊里，你还可以保存笔记、写作灵感、研究主题、截稿日期、SciX 作者身份和个人文献库，并查看每日推荐。这些资料按用户分开保存，不会在群里显示。每天的定时任务还会把临近的截稿日期、新引用和相关论文放进你的主动素材账本，小青可以在私聊中提起。

插件名和数据目录是 `ads_paper`，凭据键是 `ads_token`。

---

## 使用条件

- `search`、`author`、`abstract`、`stats`、`journal`、`cite`、`cite-network`、`related`、`summarize`、`daily` 和 `ref_add` 都需要 SciX API Token。你可以在 [SciX 账户设置](https://scixplorer.org/user/settings/token)生成，原 NASA ADS Token 也可以使用。`note`、`writing`、`topics`、`deadline`、`me`、`refs` 只读写本地资料，不需要 Token。
- `aiohttp` 用来发送 HTTP 请求，随基础安装一起安装。缺少它时插件不会加载，启动日志有一条 `plugin.load.failed`。
- 想看中文摘要，要配置统一 AI 的 `summary` route。route 决定一项 AI 任务使用哪些模型。没有配置时，`/paper summarize` 会显示摘要原文。
- 找不到 SciX 摘要时，插件会查询 arXiv 和 Europe PMC 的公开接口，它们不需要凭据。

---

## 命令

配置 Token 后，先查一组论文：

```text
/paper search abs:"fast radio burst" --rows 3
/paper abstract 2401.12345
/paper cite 2401.12345
```

第一条会显示符合条件的论文总数和最多 3 篇结果。第二条显示指定论文的信息和摘要，第三条导出 BibTeX。没有查到论文，或无法识别编号时，回复会说明原因。

| 命令 | 场景 | 功能 |
|---|---|---|
| `/paper search <检索式> [选项]` | 群聊、私聊 | 按条件查论文，显示总数和当前一页 |
| `/paper author <作者> [选项]` | 群聊、私聊 | 查作者的论文，默认从新到旧排列 |
| `/paper abstract <ID>...` | 群聊、私聊 | 查看一篇或多篇论文的信息与摘要原文 |
| `/paper stats <检索式>` | 群聊、私聊 | 统计论文总数、引用，以及年份、类型、期刊和关键词 |
| `/paper journal <刊名或缩写>` | 群聊、私聊 | 查询期刊缩写 bibstem |
| `/paper cite <ID>... [--format 格式]` | 群聊、私聊 | 导出 BibTeX 等引用格式 |
| `/paper cite-network <ID>` | 群聊、私聊 | 查看引用这篇论文的文献和它的参考文献 |
| `/paper related <ID>` | 群聊、私聊 | 查找内容相近的论文 |
| `/paper summarize <ID>` | 群聊、私聊 | 查看中文摘要或摘要原文 |
| `/paper note <ID> [内容]` | 私聊 | 只给 ID 时查看笔记，带内容时新增一条 |
| `/paper note del <ID> <序号>` | 私聊 | 删除一条笔记，序号取自查看结果，从 1 开始 |
| `/paper writing [章节 [想法]]` | 私聊 | 不带参数列出章节，只给章节时查看，再带想法时新增一条。章节是一个不含空格的词 |
| `/paper writing del <章节> <序号>` | 私聊 | 删除章节里的一条写作灵感 |
| `/paper topics` | 私聊 | 查看每日推荐使用的研究主题 |
| `/paper topics add <关键词>` | 私聊 | 添加研究主题。关键词可以含空格，按小写保存，重复添加会提示已存在 |
| `/paper topics remove <关键词>` | 私聊 | 删除一个研究主题 |
| `/paper topics clear` | 私聊 | 清空全部研究主题 |
| `/paper deadline` | 私聊 | 查看截稿日期，按日期从早到晚排列 |
| `/paper deadline add <名称> <YYYY-MM-DD>` | 私聊 | 添加截稿日期，名称可以含空格 |
| `/paper deadline del <序号>` | 私聊 | 按查看结果的序号删除截稿日期，并撤回账本里还没说出的提醒 |
| `/paper daily` | 私聊 | 按研究主题推荐当天的新论文，日期使用 Bot 配置的时区 |
| `/paper me [ORCID\|"姓, 名"\|clear]` | 私聊 | 查看、保存或清除你在 SciX 上的作者身份 |
| `/paper ref_add <ID>` | 私聊 | 把一篇论文的 BibTeX 加入个人文献库，已有同一引用键时不重复添加 |
| `/paper refs` | 私聊 | 查看个人文献库，每条显示标题（最多 60 字），没有标题时显示条目类型和引用键 |
| `/paper help` | 群聊、私聊 | 查看插件帮助 |

`/help ads_paper` 列出子命令，`/help paper search` 这样写到具体子命令时，显示它的用法和正确、错误示例。`/paper abs` 是 `/paper abstract` 的别名，`/paper 帮助` 等同于 `/paper help`。`note del`、`writing del` 和 `deadline del` 里的 `del` 也可以写 `delete` 或 `删除`。`add` 可以写 `添加`，`topics remove` 可以写 `rm` 或 `删除`，`topics clear` 可以写 `清空`，`/paper me clear` 可以写 `清除`。

笔记按照你输入的论文 ID 保存。以后查看或删除时，要使用同样的写法，不会在 Bibcode、arXiv 编号和 DOI 之间自动转换。

> [!WARNING]
> 删除笔记、写作灵感、研究主题或截稿日期时，会立即删除，没有二次确认。`/paper topics clear` 会清空你的所有研究主题，`/paper me clear` 会清除作者身份。插件不能恢复这些内容，删除前请先查看并备份需要保留的资料。

### 论文标识

`ID` 可以是下面任意一种写法。带 `...` 的命令一次最多接受 8 个，用空格分开：

| 写法 | 示例 |
|---|---|
| Bibcode，SciX 使用的论文编号 | `2018NatAs...2..206B` |
| arXiv 编号，忽略版本号 | `2401.12345`、`2401.12345v2`、`astro-ph/0701089`、`arXiv:2401.12345` |
| DOI | `10.1038/s41550-017-0377-9`、`doi:10.1038/…` |
| 链接 | `arxiv.org` 的 abs/pdf/html、`doi.org`、SciX 与 ADS 的摘要页 |

插件会通过 SciX 的 `identifier` 字段一次查找所有编号。预印本编号和曾用的 bibcode 也会找到正式发表的记录。无法识别的写法不会发送给 SciX，回复会逐个说明“无法识别”或“SciX 未收录”。

### 检索式

检索式用来告诉 SciX 你想找什么。例如，想查标题里同时有两个词的论文，可以写 `title:"fast radio"`。

`search` 和 `stats` 会把检索式原样交给 SciX。多个条件用空格隔开时，表示同时满足。你也可以使用 `AND`、`OR`、`NOT` 和括号。只写一个普通词时，SciX 会查标题、摘要和关键词。双引号表示按完整短语查找。

| 写法 | 查找内容 |
|---|---|
| `title:"…"`、`abs:"…"`、`full:"…"` | 标题；标题、摘要和关键词；全文 |
| `author:"Zhang, B"`、`author:"^Zhang, B"` | 作者；第一作者 |
| `year:2020-2024` | 年份范围 |
| `bibstem:NatAs` | 期刊缩写，可以用 `/paper journal` 查询 |
| `property:refereed`、`doctype:article` | 同行评议论文；文献类型 |
| `collection:planetary` | 学科库，也可以用 `astronomy`、`heliophysics`、`earthscience` |
| `object:"M31"`、`uat:"exoplanets"` | 天体；UAT 天文学主题词 |
| `citations(bibcode:X)`、`references(bibcode:X)` | 引用 X 的论文；X 的参考文献 |
| `similar(bibcode:X)` | 摘要内容与 X 相近的论文 |
| `reviews(…)`、`useful(…)`、`trending(…)` | 引用这批论文最多的文献，通常是综述；这批论文最常引用的文献；读过这批论文的人最近还在读的文献 |

直接写期刊名称，只会把它当作普通词查找。需要限定期刊时，请使用 `bibstem:`。括号或引号不成对、字段名后缺少内容等错误会让 SciX 返回 HTTP 400，命令会告诉你检索式有问题。

### 列表选项

`search` 和 `author` 可以使用下面的选项，放在前面或后面都可以：

| 选项 | 作用 |
|---|---|
| `--rows N` | 每页 1～25 篇，默认 10 篇。带 `--abs` 或 `--hl` 时最多 10 篇，用 `--page` 查看后面的结果 |
| `--page N` | 页码，最深可以查看到约第 2000 条，具体取决于每页篇数 |
| `--sort relevance\|citations\|date\|reads` | 按相关度、引用次数、发表时间或近期阅读量排序。`search` 默认用 `relevance`，`author` 默认用 `date` |
| `--abs` | 为每篇附上不超过 400 字的摘要节选 |
| `--hl` | 为每篇最多显示 3 段摘要或正文中的命中原句，并用【】标出对应词语 |

`--hl` 优先标出检索式里用双引号括起来的短语。没有短语时，会使用整条检索式。想看正文怎样描述某个内容，可以配合 `full:"…"` 使用。

不认识的 `--选项` 或超出范围的值，会在请求 SciX 前提示错误。

每页开头会显示符合条件的总数、当前范围和排序方式。每篇会显示标题、前三位作者与作者总数、年份、期刊、是否经过同行评议、被引次数、Bibcode、arXiv 编号和 SciX 链接。期刊论文不单独标出类型，其他文献会显示类型。单篇 `abstract` 还会显示 DOI。

还有下一页时，末尾会给出命令。Agent 也会收到这条命令，用来继续查看。

### 摘要来源

有些论文在 SciX 中没有摘要，所以 `abstract`、`summarize` 和 `--abs` 会按下面的顺序查找，并标明来源：

1. SciX 记录中的摘要。
2. 论文有 arXiv 编号时，查找 arXiv 预印本的摘要。多篇论文会一次查完。
3. 论文有出版商 DOI 时，查询 Europe PMC。

SciX 接口不会返回部分出版商的摘要，例如 Springer Nature 各刊、Ap&SS 和 Experimental Astronomy，因此需要从后两处补充。预印本摘要的文字可能与正式发表版本不同。

如果后两处请求失败，插件会记录 `abstract.source_failed`。这篇论文会按没有摘要处理，命令仍会完成。三处都没有摘要时，回复会明确说明没有可用的公开摘要。SciX Token 只会发送给 `api.scixplorer.org`，不会发送给 arXiv 或 Europe PMC。

### 统计与其他命令

`/paper stats` 会同时发出 6 个只返回统计结果的请求，显示：

- 论文总数，以及被引总数、平均次数和单篇最高次数。
- 同行评议和开放获取论文的数量。
- 按年份、文献类型、期刊和关键词统计的数量。期刊和关键词各显示前 8 项。年份从早到晚排列，超过 40 个时，把更早的合并为一项。

想比较不同方向、期刊或年份时，分别运行一次 `/paper stats`。

`/paper cite` 的 `--format` 可以使用 `bibtex`（默认）、`bibtexabs`、`aastex`、`mnras`、`icarus`、`soph`、`ieee`、`ris` 或 `endnote`。

`/paper cite-network` 显示引用这篇论文的文献总数、参考文献总数，以及两边各自被引次数最多的 5 篇。想看完整列表，请使用 `citations(…)` 或 `references(…)` 检索。

`/paper related` 用 `similar(…)` 比较摘要文字，最多显示 8 篇相近论文。SciX 需要十几秒计算结果，这条命令的请求最多等 45 秒，其他请求最多等 30 秒。

`/paper journal` 最多列出 15 种匹配的期刊，每行是 bibstem 和刊名。

使用 `/paper daily` 前，先用 `/paper topics add <关键词>` 添加研究主题。它按 SciX 的 `entdate`（论文进入 SciX 的日期）选出当天的新记录，日期使用 Bot 配置的时区，最多显示 10 篇，按 bibcode 升序排列。

`/paper me` 保存你在 SciX 上的作者身份，用来查找谁引用了你的论文。可以发送 ORCID、`orcid.org` 链接，或作者名。输入里有 ORCID 时优先使用它。作者名写成“姓, 名”通常更准确。重新设置会覆盖已保存的身份，`/paper me clear` 可以清除身份。

保存后，回复会给出检索式，例如 `orcid:"0000-0002-1825-0097"`。请把它放进 `/paper search`，检查结果是不是你的论文。

`/paper summarize` 会根据配置显示：

- `summary` route 可用时，显示中文摘要，并说明使用了哪个来源的摘要。
- 没有配置 AI 时，显示摘要原文，并提醒你怎样启用中文摘要。
- 中文摘要生成失败时，显示摘要原文和错误说明。

### 主动素材

设置作者身份、研究主题或截稿日期后，小青可以在私聊中提醒你临近的截稿日期，也可以聊起新引用和相关论文。定时任务 `ads_paper_offers` 每天 09:00 执行，时间使用 Bot 配置的时区。它使用 `silent` 模式，只把素材放进账本，不会直接发消息。

素材只会放进你私聊范围（形如 `u-2-qq-gezdg`）的账本，不会放进群账本：

| 种类 `kind` | 查找内容 | `dedupe_key` | 重要度 `importance` | 主题标签 `tags` | 时间 |
|---|---|---|---|---|---|
| `deadline` | `/paper deadline` 中从今天到 7 天后的截稿日期 | 添加日期时分配的 `deadline:<随机编号>` | 0.9 | `["deadline"]` | `due_at` 和 `expires_at` 都设为截稿当天结束 |
| `citation` | `citations(<作者身份>)`：引用你论文的文章 | bibcode | 账本默认的 0.5 | `["citation"]` | 提交 3 天后过期 |
| `topic_paper` | 与你的研究主题相关的论文，匹配主题的方法与 `/paper daily` 相同 | bibcode | 账本默认的 0.5 | `topic_paper` 加上研究主题，超过 24 字的主题不用，总共最多 5 个 | 提交 3 天后过期 |

每天按两步处理，避免 SciX 响应慢时耽误截稿提醒：

1. 先把所有人的截稿日期交给账本。这一步只读取本地资料。
2. 再逐个查询每个人的论文，查完一个人就把他的论文交给账本。

Core 默认最多等待这次任务 60 秒（`plugin_execution.timeout_seconds`）。超时后，还没查完的论文会留到下次任务，但截稿日期已经先交给账本。

账本限制每个来源在 24 小时内收到的素材数量，设置项是 `max_offers_per_source_per_day`，默认 10 条。截稿日期比论文更重要。即使前一天的论文占满了名额，截稿日期也会替换这个来源中排在最后的论文。

每天只检查最近 2 天进入 SciX 的论文，新引用和相关论文各最多 5 篇。先检查新引用，两类结果出现同一篇时只提交一次。

账本的 `detail` 会写明为什么推荐这篇论文，以及标题、作者、期刊、引用次数、编号和链接。截稿日期的 `detail` 包含名称和日期。每天再次查到同样的内容时，账本会根据 `dedupe_key` 识别，30 天内不会重复提起。

`/paper deadline del` 删除截稿日期后，会通过 `companion.retract` 撤回账本里还没有说出的提醒。正在发送的消息无法撤回。账本暂时没有响应时，下次每日任务会继续尝试撤回。

修改日期时，先删除旧记录，再添加新日期。旧提醒会按上面的规则撤回。新日期位于今天到 7 天后时，会在下次任务中加入账本。清除作者身份或研究主题后，已经加入账本的论文不会撤回，它们仍会在 3 天后过期。

没有配置 SciX Token 时，只处理截稿日期。某一类论文查询失败时，会记录 `public_error` 日志，例如请求超时或额度用完时。另一类论文仍会继续处理。某个人的论文整体处理失败时，会记录日志并继续下一个人。账本关闭，或没有安装 `xiaoqing_companion` 时，仍会查询，但不会保存素材。

---

## 配置与凭据

在 `config/secrets.json` 中填写 SciX Token：

```json
{
  "plugins": {
    "ads_paper": {
      "ads_token": "SCIX_API_TOKEN"
    }
  }
}
```

需要中文摘要时，再在 `config/config.json` 的 `ai.routes` 里为 `ads_paper.summary` 选择模型。下面的模型简称来自 `config/config.json.example` 的 `ai.models`：

```json
{
  "ai": {
    "routes": {
      "ads_paper.summary": ["deepseek-pro", "glm-5.2"]
    }
  }
}
```

`summary` route 的默认参数由插件声明：`temperature` 0.7、最多输出 1200 token、单次请求最长 60 秒、一次调用总共最长 90 秒、不重试。需要覆盖时，把 route 写成带 `models` 的对象，字段见[配置文档](../../docs/06-configuration.md#插件-route)。模型服务的地址、模型简称和 route 的完整写法见 [AI/VLM 注册表](../../docs/06-configuration.md#aivlm-注册表)，API Key 写在 `secrets.ai.providers`。SciX Token 只用来查论文，`summary` route 只用来生成中文摘要，两者要分别配置。

---

## 数据

数据保存在 `data/ads_paper/`：

| 文件 | 内容 |
|---|---|
| `paper_notes.json` | 每位用户自己的论文笔记 |
| `writing_ideas.json` | 写作灵感 |
| `research_topics.json` | 每日推荐使用的研究主题 |
| `deadlines.json` | 截稿日期，以及尚未完成的提醒撤回 |
| `author_identities.json` | 每个人的 SciX 作者身份，使用 ORCID 或作者名 |
| `references_<owner_scope>.bib` | 个人 BibTeX 文献库 |

> [!WARNING]
> 在私聊中使用 `/xc reset` 时，Core 会通过 `plugin.json` 中的 `forget` 删除你的作者身份和研究主题。笔记、写作灵感、截稿日期和文献库会保留。重置后要继续接收新引用和相关论文，需要重新设置作者身份和研究主题。

用 `/link` 把副账号绑定到主账号时，副账号已有的资料算作已有数据，用 `--merge` 确认后，Core 通过 `owner_data` 声明的 `migrate_owner` 搬迁：笔记、写作灵感、研究主题和截稿日期改归主账号，作者身份也移到主账号，两边都有时保留主账号的。文献库合并成主账号的那一份，引用键相同的条目只留一份。

JSON 文件使用原子写入：先完整写好临时文件，再一次替换原文件，避免留下只写了一半的内容。

某个 JSON 文件无法正常读取时，相关命令会返回错误，原文件留在原处，插件不会继续修改它。管理员手动修复或恢复这个文件后，重新执行命令即可继续使用。

检索结果和摘要不会保存到磁盘，每次使用命令都会重新查询。

---

## 排障

按顺序检查，每一步都会告诉你哪部分出了问题：

1. 发送 `/paper search abs:"fast radio burst" --rows 3`。能显示论文，说明 SciX Token 和网络可用。Token 无效时会显示 HTTP 401 和重新生成的网址，额度用完时会显示 HTTP 429。
2. 发送 `/paper cite 2401.12345`。能显示 BibTeX，说明论文编号识别和引用导出都可用。
3. 发送 `/paper abstract 2018NatAs...2..206B`。查看摘要标明的来源，确认 SciX 没有摘要时，补充来源是否可用。
4. 发送 `/paper summarize 2401.12345`。能显示中文摘要，说明 `summary` route 可用。只有原文时，按回复中的提示检查 AI 配置。
5. 仍有问题时，查看下面的日志。同一条命令的日志使用相同的 request ID：
   - SciX 返回 400、401 或 429 时，`scix.request_rejected` 会记录状态码。其他 HTTP 状态码写在回复的“操作失败”里，用 request ID 可以找到对应的 `public_error`。
   - 补充摘要失败时，`abstract.source_failed` 会记录来源名称。
   - 使用的 route 和 profile 记录在 Core 的 `ai.request.settings`（DEBUG 级）和 `ai.route.fallback` 中。
   - 笔记、写作灵感、研究主题、截稿日期或作者身份的 JSON 文件读不懂时，日志会出现 `storage.corrupt`。`ref_add` 时文献库或这次导出的 BibTeX 解析失败，日志会出现 `bibtex.parse_failed`。两种情况原文件都保持不变。

---

## 开发验证

```bash
python -m pytest tests/plugins/ads_paper -q
python -m ruff check plugins/ads_paper
```
