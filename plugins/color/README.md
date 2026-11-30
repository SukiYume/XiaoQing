# 🎨 Color

看到一个喜欢的颜色，想知道它叫什么，或想找一种好看的传统色，都可以发送 `/color`。插件收录 526 种中国传统色，也能查恒星的光谱色。Bot 管理员还可以给当前会话添加自定义颜色。

从一种颜色名开始：

```text
/color 乳白
```

小青会给出名称、拼音和三种颜色值，方便复制到设计软件中：

```text
名称：乳白
拼音：rubai
RGB：249, 244, 220
HEX：#f9f4dc
CMYK：4, 5, 18, 0
```

也可以直接发送 `/color #66CCFF --picture`。收录色里没有完全相同的颜色时，小青会找出最接近的一种。安装绘图依赖后，它还会附上一张显示 `#66CCFF` 的 PNG 色卡。

---

## 🔐 使用条件

- 命令支持群聊与私聊。
- 生成 PNG 色卡需要 `matplotlib` 与 `numpy`，随 `python -m pip install -e ".[plugins]"` 安装。它们在 Manifest（插件清单 `plugin.json`）中是可选依赖。缺失时插件仍会加载，查询、搜索等文字功能不受影响，只是所有回复都不附色卡，日志会记录 `image.dependency_missing`。
- 添加和删除自定义色需要 Bot 管理员身份（`config/secrets.json` 的 `admin_user_ids`）。

---

## ⌨️ 命令

<!-- manifest-command-aliases:start -->
| 功能 | 推荐入口 | Manifest 等价别名 |
| --- | --- | --- |
| 颜色查询与管理 | `/color` | `/颜色` `/色彩` |
<!-- manifest-command-aliases:end -->

| 功能 | 用法 | 说明 |
| --- | --- | --- |
| 直接查询 | `/color <名称、拼音、HEX、RGB或CMYK>` | 自动识别输入，名称不够明确时按名称或拼音搜索 |
| 浏览目录 | `/color list [页码]` | 分页列出名称、拼音和 HEX，每页 20 种 |
| 搜索 | `/color search <关键词> [--page 页码]` | 按名称或无声调拼音搜索，每页 20 种 |
| 随机颜色 | `/color random [--picture]` | 从内置色和当前聊天自定义色中随机选择 |
| 恒星颜色 | `/color star <光谱型>` | 查询恒星光谱型颜色，直接输入 `G2V` 也可以 |
| 光谱型目录 | `/color stars [筛选词] [--page 页码]` | 分页列出或筛选光谱型，每页 30 个 |
| 添加自定义色 | `/color add <名称> <RGB或HEX>` | Bot 管理员为当前聊天添加自定义色 |
| 删除自定义色 | `/color delete <名称>` | Bot 管理员删除当前聊天的自定义色 |
| 生成色卡 | 在具体颜色查询后加 `--picture` | 附加输入色或收录色的 PNG 色卡 |
| 帮助 | `/color help` | 显示精简的常用入口 |

RGB 和 CMYK 的数值可以用逗号或空格隔开。直接查询时，三个整数按 RGB 处理，四个整数按 CMYK 处理。

`list`、`search` 和 `stars` 的回复会显示总页数，并给出能直接复制的上一页或下一页命令。查询恒星颜色或添加自定义色时，只要绘图环境可用，小青会自动附上色卡，不需要加 `--picture`。

添加自定义色时，插件先检查末尾是不是三个整数。例如 `/color add 深蓝 0 0 255` 会把 `0 0 255` 看作 RGB。只写一组三位值时，它仍按 HEX 处理，例如 `/color add 蓝 00f`。

### 选项写法

`/color name 乳白 -p` 也可以写成 `/color -n 乳白 -p`。下面这些子命令都可以换成选项：

| 选项 | 等价子命令 |
| --- | --- |
| `-n`、`--name` | `name` |
| `-r`、`--rgb` | `rgb` |
| `-x`、`--hex` | `hex` |
| `-c`、`--cmyk` | `cmyk` |
| `-l`、`--list` | `list` |
| `-q`、`--search`、`-a`、`--accord` | `search` |
| `-s`、`--stellar` | `star` |
| `-t`、`--spectype` | `stars` |
| `-w`、`--write` | `add` |
| `-d`、`--delete` | `delete` |
| `-h`、`--help` | `help` |

加 `-p` 或 `--picture` 可以生成色卡。翻页可用 `--page`；颜色目录也可以直接写页码，例如 `/color list 2`。

---

## 💡 示例

```text
/color 乳白
/color rubai
/color #F9F4DC
/color 249 244 221 --picture
/color list 2
/color search 红
/color search hong --page 2
/color random
/color G2V
/color stars M
/color add "品牌 蓝" 45 134 255
/color delete "品牌 蓝"
```

---

## 💾 数据资产

下面两份数据随项目发行，插件在使用前会检查：

| 文件 | 内容与校验 |
| --- | --- |
| `plugins/color/color.json` | 526 条传统色，检查名称、拼音、RGB、HEX、CMYK、条数上限，以及名称是否重复 |
| `plugins/color/stellar_colors.txt` | 105 行主序星温度网格，检查表头、行数上限、行长、数值范围和 HEX 格式 |

恒星色数据来自 Harre 与 Heller 的 *Digital color codes of stars*：[DOI 10.1002/asna.202113868](https://doi.org/10.1002/asna.202113868)、[arXiv:2101.06254](https://arxiv.org/abs/2101.06254)。

同一种光谱型可能有多个温度。精确查询会按原表顺序显示第一条，并告诉你这种类型的温度范围。光谱型目录每页显示 30 个。

---

## 🎨 自定义颜色

Bot 管理员可以添加当前会话专用的颜色，例如：

```text
/color add "品牌 蓝" #3366ff
```

添加成功后，发送 `/color "品牌 蓝"` 就能查到它。不同群使用各自的自定义色，同一个群的成员都能查询。私聊颜色只供当前用户查询。

添加和删除只接受 `add`、`delete` 子命令以及它们的别名。权限在 `plugin.json` 中声明，由 Core 在命令执行前检查。如果把 `-w` 放在其他参数后面，小青会提示正确用法，不会写入颜色。

```text
data/color/custom_colors_group_<群号>.json
data/color/custom_colors_private_<用户号>.json
```

每个群或私聊最多保存 200 条、256 KiB。颜色名为 1～64 个字符，包含空格时要用引号。

进程内锁让同一小青进程里的修改依次进行。插件还会先写好完整的临时文件，再替换旧文件，避免只写一半。

自定义色文件损坏时，插件会保留原文件供你排障。内置色仍能查询，但添加和删除会回复 `操作失败：…`。

---

## 🔐 输入与转换

- RGB 是三个 0～255 的 ASCII 整数。
- CMYK 是四个 0～100 的 ASCII 整数。
- HEX 可以写成 `RGB`、`#RGB`、`RRGGBB` 或 `#RRGGBB`。
- 查询词最多 64 个字符，添加颜色的内容最多 512 个字符，整条命令的参数最多 2048 个字符。页码为 1～1000。
- 引号没有闭合、出现控制字符或参数互相冲突时，小青会在 `❌` 后说明原因。

输入的颜色没有完全匹配时，小青会显示最接近的收录色和差异数值：

1. 把 RGB 或 HEX 转换到 D65（标准日光白点）下的 CIE L\*a\*b\* 颜色空间。
2. 用 CIE76 色差公式比较它和收录色，选出差异最小的一种。

CMYK 会先用不针对特定打印机的标准近似公式转换成 sRGB（常见屏幕颜色空间），再按同样的方法比较。添加自定义色时，插件也用标准公式计算 CMYK，并四舍五入成整数。打印设备和纸张会影响实际颜色，需要准确印刷时请以设备的颜色配置为准。

---

## 💾 图片缓存

同名同色的色卡会重复使用。插件把颜色名和 RGB 合在一起计算 SHA-256，用结果作为文件名。缓存目录是 `data/color/images/`，最多保存 256 项、32 MiB，保留 30 天。绘图在工作线程中完成，不会阻塞小青处理消息。

日志里只有操作类型、数量、字节和长度等信息，不记录查询文本、自定义名称与完整路径。

---

## 🩺 排障

| 现象 | 检查项 |
| --- | --- |
| 不知道颜色名称 | 使用 `/color list` 浏览，或 `/color search <关键词>` 搜索名称和拼音 |
| 提示参数冲突 | 直接查询或只写一个子命令，并把 `-p` 放在具体颜色后面 |
| `❌ 第 … 页超出范围（共 … 页）` | 按提示中的总页数重试。颜色搜索用 `--page` 写页码 |
| 自定义色写入被拒绝 | 核对 Bot 管理员身份、群号或用户 ID、颜色名和容量上限 |
| 只有文字，没有色卡 | 安装 `matplotlib` 与 `numpy`，检查数据目录写权限和日志中的 `image.dependency_missing`、`image.cache_budget_exceeded` 与 `public_error` |
| `❌ 颜色数据加载失败，请检查插件资源` | 核对发行版中的 `color.json` |
| 恒星色查询回复 `操作失败：…` | 用 request ID 查日志，并核对发行版中的 `stellar_colors.txt` |

---

## ✅ 开发验证

在仓库根目录运行：

```bash
python -m pytest -q tests/plugins/color/test_color_plugin.py
python -m ruff check plugins/color
python -m mypy plugins/color
```
