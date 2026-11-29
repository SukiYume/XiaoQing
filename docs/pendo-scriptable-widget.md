# 📱 Pendo Scriptable 小组件

中文 | [English](en/pendo-scriptable-widget.md)

Pendo 提供 iPhone Scriptable 只读摘要，将近期日程、待办、财务或笔记显示在主屏。

---

## 🔐 接口与权限

| 项目 | 值 |
|---|---|
| 摘要接口 | `GET /api/widget/summary` |
| 日历对账接口 | `GET /api/widget/calendar?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD` |
| 模块参数 | `section=tasks\|ledger\|notes\|all\|auto` |
| 鉴权 | `Authorization: Bearer <widget_token>` |
| 权限范围 | `GET /api/widget/*` |
| 有效期 | 365 天（固定值，不可配置） |

`tasks`、`ledger` 与 `notes` 返回日程和一个指定面板，`all` 返回日程及三个面板。
`auto` 按小时在 `tasks → ledger → notes` 之间轮换。
Widget Token 是只读 Bearer 凭据，与浏览器 Cookie 会话使用独立权限范围。

---

## 📌 生成与吊销 Token

在 QQ 私聊中执行：

```text
/pendo web widget-token
```

Token 有效期固定为 365 天，不可配置。
每次签发生成独立 `jti`，服务端在 `pendo.db` 中保存摘要、用户、签发时间和绝对到期时间。

吊销当前用户的 Widget Token：

```text
/pendo web widget-revoke
```

浏览器 Cookie 会话拥有独立记录和吊销边界。

---

## 📌 Scriptable 脚本

脚本位于：

```text
plugins/pendo/web/scriptable/pendo_widget.js
```

在脚本顶部填写 Pendo Web 地址和 Widget Token：

```javascript
const BASE_URL = normalizeBaseUrl('https://example.com/pendo');
const TOKEN = 'PASTE_WIDGET_TOKEN_HERE';
```

`BASE_URL` 填手机能访问到的 Pendo Web 根地址，例如反向代理子路径 `https://example.com/pendo`。
Pendo Web 默认只监听服务器的 `127.0.0.1:12001`，手机上的 `127.0.0.1` 指手机自己，不能填入。
局域网或公网访问需要 TLS 反向代理，要求见 [Pendo 插件 README](../plugins/pendo/README.md)。

`TOKEN` 填写 `/pendo web widget-token` 返回的完整值。
接口返回 401 时，在 QQ 私聊生成新 Token，并替换脚本顶部的 `TOKEN`。

---

## 📌 摘要布局

日程范围为未来 30 天，最多返回 5 条。
待办、财务和笔记面板各自最多返回 5 条。
三种组件尺寸使用以下固定数据与布局契约：

| 尺寸 | 请求参数 | 展示内容 |
|---|---|---|
| `small` | 固定请求 `section=auto` | 日程摘要和日程列表 |
| `medium` | 读取组件参数 `tasks`、`ledger`、`notes` 或 `auto` | 左侧日程，右侧一个面板 |
| `large` | 固定请求 `section=all` | 日程、待办、财务、笔记四个区域 |

`small` 与 `large` 使用固定 section。
组件参数只控制 `medium`。
非法或空的 medium 参数回退为 `auto`。
三种尺寸共享标题、时间、正文和状态字号层级。
iPad 的两种超大尺寸沿用大号四区布局。锁屏圆形组件显示今日日程数，行内和矩形组件显示一行今日日程计数。
脚本顶部的 `SHOW_DECORATIONS` 默认为 `true`，显示三个光晕和右下角的三道弧线。设为 `false` 可单独关闭装饰图层，保留日夜渐变和正文。

财务摘要按币种分别返回和展示收入、支出及余额，金额保留对应币种标识。
当前接口提供原币汇总。
汇率换算需要额外的数据来源与规则。

---

## 📌 iPhone 设置

1. 安装 Scriptable。
2. 在 QQ 私聊执行 `/pendo web widget-token`。
3. 新建脚本并粘贴完整的 `pendo_widget.js`。
4. 设置脚本顶部的 `BASE_URL` 和 `TOKEN`。
5. 在 Scriptable App 内运行脚本，确认大号预览能显示 Pendo 内容。
6. 在 iPhone 主屏添加 Scriptable 小组件。
7. 选择 Pendo 脚本。
8. 使用中号组件时，在组件参数中填写 `tasks`、`ledger`、`notes` 或 `auto`。

自定义服务端口时，同时更新 `config.plugins.pendo.web_port` 与脚本 `BASE_URL`。

---

## 📅 订阅 Pendo 日历

1. 用 iPhone 能访问的 HTTPS 地址登录 Pendo Web，打开「设置 → 私有日历订阅」，点击「生成或更换订阅链接」并复制完整链接。
2. 在 iPhone「日历 → 日历 → 添加日历 → 添加订阅日历」中粘贴链接。系统定期拉取只读日程，刷新时间由系统安排。锁屏期间无需启动 Scriptable。
3. 更新手机上的小组件脚本，保留 `SYNC_CALENDAR_ENABLED = false`，停用旧的日历同步自动化。后续在 Pendo 编辑日程。

订阅包含当前账号下全部有有效开始时间、仍保留的历史和未来日程。重复日程按已经生成的各次、多节点日程按各节点提供。字段包括标题、起止时间（带时刻但未写结束时间的日程默认持续 1 小时）、提醒点（`VALARM`）、地点、分类、正文和备注。待办、账目、独立笔记、日记及附件属于其他数据。订阅地址只供本人使用，更换或撤销后旧地址立即失效。部署反向代理时，应让访问日志省略此接口的查询参数。

**清理旧副本。** 先在系统日历中核对订阅里的历史日程，再任选一种方式进入清理：将脚本顶部的 `RUN_CLEAN_CALENDAR` 改为 `true` 后在 Scriptable App 内直接运行（清理完改回 `false`），或在解锁的 iPhone 上打开 `scriptable:///run/pendo_widget?action=clean-calendar`（替换为实际脚本名）。填写旧可写日历名和事件开始年份范围（单次最多 100 年），查看匹配数，再选择删除或取消。可单独删除带同步标记和 ID 的事件，也可明确选择含仅带旧同步标记的事件。清理只作用于所选可写日历，手工创建且没有同步标记的事件会保留，清理完成后会自动重置该日历的同步游标。授予 Scriptable 完整日历权限即可使用清理命令。

## 📌 可选的 Scriptable 日历写入

需要继续向可写日历同步时，在脚本顶部启用开关并指定目标名称。

```javascript
const SYNC_CALENDAR_ENABLED = true;
const SYNC_CALENDAR_NAME = 'Pendo';
```

在系统日历 App 中为这个 Pendo 账号创建名称唯一的可写日历，并授予 Scriptable 完整日历访问权限。同步会读取已有事件，并更新或清理带 Pendo 标记的事件。
将 `SYNC_CALENDAR_NAME` 设为空字符串可关闭同步。

启用日历同步时，手动运行和普通运行链接都只同步日历，完成后通过通知报告结果。关闭同步后，手动运行显示大号预览。带 `action=preview` 的链接只预览，主屏组件刷新只读取摘要。

定时同步使用 iPhone「快捷指令」自带的「URL」和「打开 URL」两个动作：

1. 在「URL」中填入 `scriptable:///run/pendo_widget?action=sync-calendar`。将 `pendo_widget` 换成 Scriptable 中的实际脚本名，空格写成 `%20`。令牌保存在脚本里。
2. 添加「打开 URL」，输入选上一步的 URL。在手机解锁时运行一次，检查同步通知和系统日历里的事件。此入口只做日历同步，完成后直接结束。
3. 在已有的定时个人自动化里运行这个快捷指令，时间和重复周期可沿用原设置。支持「立即运行」的系统请选择该选项。打开 URL 会唤起 Scriptable；锁屏时 iOS 可能要求解锁。

手动运行和定时入口都通过日历接口取得完整窗口。
带 `Pendo-ID` 标记的事件按条目 ID 识别。
带同步标记但尚无 ID 的旧事件可按“标题 + 开始时间”认领一次。
无同步标记的用户事件保持原有内容和存在状态。

同步窗口由 Keychain 中的成功日游标控制：

- 首次成功运行查询过去 30 天到未来 30 天，建立完整的近期日历窗口。
- 后续运行始终至少回看过去 30 天，并查询到脚本运行日之后 30 天；若上次成功运行更早，则从该游标开始补齐间隔期间的日程。
- 单次接口窗口最多 3660 天；保存时间更早的游标从该上限覆盖的日期开始查询。
- 每次对账读取一次日历接口。设备通常查询一次目标日历，超过 1460 天的查询会分段读取。所有分段读取和对账写入完成后，脚本才保存成功日游标。
- 目标日历缺失、接口失败或事件保存失败时保留原游标，下一次运行继续处理同一窗口。

日历写入按 `Pendo-ID` 对账。
有时刻的日程通过带 UTC 偏移的 ISO 时间表示真实时刻，设备按该时刻写入日历。
服务端使用日程时间轴生成偏移，覆盖用户与设备时区不同以及夏令时回拨的重复墙钟时间。
全天日程保留纯日期语义。
同步会在写入前校验完整响应。无效条目、缺少 UTC 偏移的定时时刻或日期范围不匹配都会中止本次对账。

具体写入规则：

- 有明确时间的日程默认持续 1 小时；有效结束时间优先使用接口值。
- 仅含日期的日程写为持续 1 天的全天事件。
- 地点写入 Calendar 事件，备注写入 `[由 Pendo Widget 同步]` 和 `Pendo-ID` 标记。
- 同一 `Pendo-ID` 已存在时原地更新标题、开始时间、结束时间、全天状态和地点；字段一致时不重复保存。
- 本次完整窗口内，服务端已删除或已移出窗口的托管事件会被删除，同一 `Pendo-ID` 的重复副本也会清理。
- 多台设备同时向同一日历同步时，各设备可能同时创建同一条目。设备日历同步完成后，再单独运行一次脚本即可清理窗口内的重复副本。
- 只有同时带同步标记和 `Pendo-ID` 的事件参与自动删除；无标记事件、无 ID 旧事件和窗口外事件保持原状。

直接运行结束后，Scriptable 通过通知和控制台输出新增、更新、删除、未变化与跳过数量。
目标日历缺失时，通知提示需要创建的日历名称。

---

## 📌 交互

- 点击小号组件或中、大号组件的日程区域打开 Pendo 日程页。
- 点击待办、财务或笔记区域打开对应模块页。
- 数据编辑在 Pendo Web 页面完成。
- iOS 管理实际刷新频率，脚本提供建议刷新时间。

---

## 🔐 安全建议

- 使用 HTTPS 反向代理访问公网 Pendo Web。
- 将 Widget Token 视为个人只读数据凭据。
- Scriptable 脚本源码包含 Widget Token；脚本副本与导出文件需要按个人凭据管理。
- 手机转移、丢失或凭据暴露后执行 `/pendo web widget-revoke`。
- 通过 Pendo 日志检查用户、`jti`、到期时间和吊销结果。

Pendo 的完整 Web 鉴权与数据模型见 [插件 README](../plugins/pendo/README.md) 和 [架构说明](../plugins/pendo/ARCHITECTURE.md)。
