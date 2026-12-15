# Astro Tools 天文工具箱

读论文或处理数据时，经常要换算单位、时间和坐标，或查一个天体的位置。用 `/astro` 就能直接在聊天窗口里完成。它还能根据红移计算宇宙学距离，查询常用公式和常数。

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

## 使用条件

命令支持群聊与私聊。天文计算依赖由下面这条命令安装：

```bash
python -m pip install -e ".[astro]"
```

- Astropy 负责时间、坐标、单位和宇宙学计算。
- SciPy 用于计算宇宙学距离与时间的积分。
- Requests 用于查询 SIMBAD（`/astro obj <名称>`）。
- 这三项在 Manifest（插件清单 `plugin.json`）中都是可选依赖。缺失时插件仍会加载，但用到它们的计算不可用，并会回复 `操作失败：缺少依赖 …，请联系管理员`。太阳系内置资料（`/astro obj sun` 等）不受影响。
- 查询 SIMBAD（国际天体数据库）需要外部网络。Astropy 计算恒星时需要地球自转数据，缺少或过期时也可能联网更新，并存到它自己的用户缓存目录。

---

## 命令

| 命令 | 功能 |
|---|---|
| `/astro time [now\|jd <值>\|mjd <值>\|unix <值>\|时间值]` | 时间换算，输出 UTC、JD、MJD、Unix 和格林威治恒星时。不带参数或写 `now` 显示当前时间 |
| `/astro coord <RA> <Dec>` | 赤道坐标换算成 ICRS（常用赤道坐标系）、Galactic（银道）和 geocentric true ecliptic（地心真黄道）坐标 |
| `/astro coord galactic <银经> <银纬>` | 银道坐标转 ICRS，经纬都以度为单位 |
| `/astro coord ecliptic <黄经> <黄纬>` | 黄道坐标转 ICRS，经纬都以度为单位 |
| `/astro convert <值> <源单位> <目标单位>` | Astropy 物理单位转换，只接受这三个参数 |
| `/astro redshift <z>` | Planck18（普朗克 2018 宇宙学参数）距离与宇宙年龄，范围 `0 ≤ z ≤ 1100` |
| `/astro formula ...` | 公式查询与质量相关计算，见下表 |
| `/astro obj <名称>` | 太阳系资料或 SIMBAD 对象查询，见下表 |
| `/astro const [名称]` | 天文与物理常数，见下表 |
| `/astro help` | 插件帮助。每个子命令后加 `help` 或 `帮助` 查看它的用法 |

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

### 时间与坐标

`time` 不带前缀的数字按绝对值大小识别：不小于 1e8 当作 Unix 时间戳，不小于 2400000 当作 JD，更小的当作 MJD。想避免误判，就像 `/astro time unix 1706616000` 这样写明类型。其他输入按 ISO 时间解析，例如 `2026-10-27T12:00:00`，没有时区时按 UTC。

`coord` 的赤道坐标里，RA 含冒号或 `h`、`m`、`s` 时按时角，纯数字按度；Dec 按度，也可以写成度分秒。

### 红移

`redshift` 返回光度距离、角直径距离、共动距离、回溯时间（光行时）、当时的宇宙年龄和尺度因子。光度距离小于 1000 Mpc 时距离以 Mpc 显示，否则以 Gpc 显示。

### 公式

| 命令 | 内容 |
|---|---|
| `/astro formula`、`/astro formula list` | 列出全部公式 |
| `/astro formula <名称>` | 查看一条公式：`dm` 色散量，`redshift` 红移，`luminosity` 光度距离，`flux` 流量密度，`blackbody` 黑体辐射，`parallax` 视差距离，`schwarzschild` 史瓦西半径，`stellar_luminosity` 主序星质光关系，`stellar_lifetime` 主序星寿命 |
| `/astro formula calc schwarzschild <质量>` | 计算史瓦西半径，单位 km |
| `/astro formula calc luminosity <质量>` | 估算主序星光度，算法见“主序星估算” |
| `/astro formula calc lifetime <质量>` | 按 `10¹⁰ × M^-2.5` 年估算主序寿命，`M` 是质量 |

`calc` 的质量以太阳质量为单位，必须是有限的正数。

### 天体

| 命令 | 内容 |
|---|---|
| `/astro obj sun`、`moon`、`earth` | 太阳、月球和地球的内置资料 |
| `/astro obj mercury`、`venus`、`mars`、`jupiter`、`saturn`、`uranus`、`neptune` | 八大行星的内置资料 |
| `/astro obj <其他名称>` | 到 SIMBAD 查询坐标、类型、V 星等和光谱型 |

内置资料不依赖 Astropy 和网络。这些名称后面不能再跟参数，也不会转成 SIMBAD 查询。SIMBAD 会统一目录名的写法，`M31`、`M 31` 和 `NGC224` 都能查到，查不到时回复“未找到天体”。

### 常数

`/astro const` 列出全部常数名。`/astro const <名称>` 显示值、单位和科学计数法数值，名称不分大小写，也可以用别名：

| 名称 | 别名 | 常数 |
|---|---|---|
| `c` | `speed`、`light` | 光速 |
| `g` | `gravity` | 引力常数 |
| `h` | `planck` | 普朗克常数 |
| `k` | `boltzmann` | 玻尔兹曼常数 |
| `sigma` | `stefan` | 斯特藩-玻尔兹曼常数 |
| `me` | `electron` | 电子质量 |
| `mp` | `proton` | 质子质量 |
| `m_sun` | `sun_mass` | 太阳质量 |
| `r_sun` | `sun_radius` | 太阳半径 |
| `l_sun` | `sun_luminosity` | 太阳光度 |
| `au` | | 天文单位 |
| `pc` | `parsec` | 秒差距 |
| `ly` | `light_year` | 光年 |
| `h0` | `hubble` | 近似哈勃常数，70 km/s/Mpc |

发送 `/astro formula` 可查看公式名，发送 `/astro convert` 可查看常用单位。参数边界和错误样例可通过 `/help astro_tools` 查看。

---

## 配置与数据

插件无需配置，也不在项目里保存数据文件，每次都按输入即时计算。当前时间由 Astropy 给出，SIMBAD 查询经 Core 的 HTTP 请求发出。

### SIMBAD 查询

插件先查 CDS 主站，主站返回错误状态或连不上时，用剩下的时间改查 CDS 列出的哈佛镜像。下面的 14 秒是两次请求合计的时限。

天体名称最多 256 个字符。连接最多等 3 秒，每次等待响应数据最多 12 秒，整个 HTTP 请求最多 14 秒，连同结果处理总共最多等 15 秒。达到 15 秒的总时限时，小青回复 `SIMBAD 查询超时，请稍后再试。` 如果 HTTP 请求先出错或超时，则回复 `操作失败：…`。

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

例如 2 倍太阳质量的估算结果约为 17 倍太阳光度。各段使用约数，边界会有小幅跳跃，所以结果只适合经验估算。寿命另用 `/astro formula calc lifetime <质量>` 计算。

---

## 排障

1. 发送 `/astro const`，确认命令能响应。
2. 发送 `/astro const c`，确认 Astropy 可用。
3. 发送 `/astro time now`，确认时间和恒星时计算可用。
4. 发送 `/astro redshift 0.5`，确认 SciPy 可用于宇宙学积分。
5. 发送 `/astro obj M31`，确认能访问 SIMBAD。

输入错误、单位错误和 SIMBAD 查询达到 15 秒总时限时，小青会直接回复，不写日志。其他 SIMBAD 请求失败和意外错误会回复 `操作失败：…`，其中包含原因、异常类型、出错位置和 request ID。用 request ID 可以找到日志中的 `public_error`，它带组件名、失败类别、异常类型和位置，不带异常消息。

---

## 开发验证

```bash
python -m pytest tests/plugins/astro_tools/test_astro_tools.py -q
python -m ruff check plugins/astro_tools tests/plugins/astro_tools/test_astro_tools.py
```
