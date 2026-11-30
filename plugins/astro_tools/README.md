# 🔭 Astro Tools 天文工具箱

读论文或处理数据时，经常要换算单位、时间和坐标，或查一个天体的位置。用 `/astro` 就能直接在 QQ 里完成。它还能根据红移计算宇宙学距离，查询常用公式和常数。

例如，把 3 Jy 的流量密度换算成 mJy：

```text
/astro convert 3 Jy mJy
```

小青会回复：

```text
📐 单位转换
3.0 Jy = 3000 mJy
```

发送 `/astro time now`，可以查看当前的 UTC、儒略日（JD）、修正儒略日（MJD）、Unix 时间戳和格林威治恒星时。

---

## 🔐 使用条件

命令支持群聊与私聊。天文计算依赖由下面这条命令安装：

```bash
python -m pip install -e ".[astro]"
```

- Astropy 负责时间、坐标、单位和宇宙学计算。
- SciPy 用于计算宇宙学距离与时间的积分。
- 两者在 Manifest（插件清单 `plugin.json`）中都是可选依赖。缺失时插件仍会加载，但用到它们的计算不可用，并会回复 `操作失败：缺少依赖 …，请联系管理员`。太阳系内置资料（`/astro obj sun` 等）不受影响。
- 查询 SIMBAD（国际天体数据库）需要外部网络。Astropy 计算恒星时需要地球自转数据，缺少或过期时也可能联网更新，并存到它自己的用户缓存目录。

---

## ⌨️ 命令

| 命令 | 功能 |
|---|---|
| `/astro time ...` | ISO、JD、MJD、Unix 和当前时间 |
| `/astro coord ...` | ICRS（常用赤道坐标系）、Galactic（银道）和 geocentric true ecliptic（地心真黄道）坐标 |
| `/astro convert <值> <源单位> <目标单位>` | Astropy 物理单位转换 |
| `/astro redshift <z>` | Planck18（普朗克 2018 宇宙学参数）距离与宇宙年龄，范围 `0 ≤ z ≤ 1100` |
| `/astro formula ...` | 公式查询与质量相关计算 |
| `/astro obj <名称>` | 太阳系资料或 SIMBAD 对象查询 |
| `/astro const [名称]` | 天文与物理常数 |
| `/astro help` | 插件帮助 |

下面这些命令都可以直接发送：

```text
/astro time now
/astro time unix 1706616000
/astro coord 12:30:00 +15:00:00
/astro coord galactic 120 30
/astro convert 1 pc ly
/astro redshift 0.5
/astro obj M31
/astro const ly
```

不带前缀的时间数字会按大小识别为 Unix、JD 或 MJD。想避免误判，就像 `/astro time unix 1706616000` 这样写明类型。

发送 `/astro formula` 可查看公式名，发送 `/astro const` 可查看常数名与别名，发送 `/astro convert` 可查看常用单位。参数边界和错误样例可通过 `/help astro_tools` 查看。

---

## ⚙️ 配置与数据

插件无需配置，也不在项目里保存数据文件，每次都按输入即时计算。当前时间由 Astropy 给出，SIMBAD 查询经 Core 的 HTTP 请求发出。

### SIMBAD 查询

天体名称最多 256 个字符。连接最多等 3 秒，每次等待响应数据最多 12 秒，整个 HTTP 请求最多 14 秒，连同结果处理总共最多等 15 秒。达到 15 秒的总时限时，小青回复 `SIMBAD 查询超时，请稍后再试。`如果 HTTP 请求先出错或超时，则回复 `操作失败：…`。

### 单位大小写

物理单位的大小写会改变含义，例如 `MJy` 与 `mJy` 相差 10⁹ 倍。插件先按 Astropy 的标准大小写解析，失败后再尝试内置别名。因此 `3 jy mjy` 也能换算，同时 `MJy` 与 `mJy`、`MK` 与 `mK`、`Mpc` 与 `mpc` 仍保持各自前缀的含义。

插件还会在计算前检查数值、坐标和单位，以及红移范围。格式错误、超出范围或两种单位无法互换时，小青会直接告诉你哪里有问题。

### 主序星估算

`/astro formula calc luminosity <质量>` 用质量估算主序星光度。质量 `M` 和算出的光度都以太阳为单位，不同质量使用不同公式：

| 质量范围 | 光度 |
| --- | --- |
| 小于 0.43 | `0.23 M^2.3` |
| 大于等于 0.43，小于 2 | `M^4` |
| 大于等于 2，小于 20 | `1.5 M^3.5` |
| 大于等于 20 | `2500 M` |

例如 2 倍太阳质量的估算结果约为 17 倍太阳光度。各段使用约数，边界会有小幅跳跃，所以结果只适合经验估算。`/astro formula calc lifetime <质量>` 则用另一套寿命近似，单独计算主序寿命。

---

## 🩺 排障

1. 发送 `/astro const`，确认命令能响应。
2. 发送 `/astro const c`，确认 Astropy 可用。
3. 发送 `/astro time now`，确认时间和恒星时计算可用。
4. 发送 `/astro redshift 0.5`，确认 SciPy 可用于宇宙学积分。
5. 发送 `/astro obj M31`，确认能访问 SIMBAD。

输入错误、单位错误和 SIMBAD 查询达到 15 秒总时限时，小青会直接回复，不写日志。其他 SIMBAD 请求失败和意外错误会回复 `操作失败：…`，其中包含原因、异常类型、出错位置和 request ID。用 request ID 可以找到日志中的 `public_error`，它带组件名、失败类别、异常类型和位置，不带异常消息。

---

## ✅ 开发验证

```bash
python -m pytest tests/plugins/astro_tools/test_astro_tools.py -q
python -m ruff check plugins/astro_tools tests/plugins/astro_tools/test_astro_tools.py
```
