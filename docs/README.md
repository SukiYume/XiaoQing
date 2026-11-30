# 📚 XiaoQingBot 文档目录

中文 | [English](en/README.md)

第一次安装小青，请从[快速开始](01-getting-started.md)看起。已经装好、想知道某项功能怎么用，请查[插件使用手册](09-plugins.md)。想开发插件或排查问题，可以按下面的表格找到对应章节。

## 📚 主题索引

| 文档 | 你能找到什么 | 适合谁看 |
|---|---|---|
| [00 - 项目概览](00-overview.md) | 小青能做什么、有哪些限制，以及主要概念和目录 | 所有读者 |
| [01 - 快速开始](01-getting-started.md) | 怎样安装、配置、连接 OneBot、启动，以及收到第一条回复 | 新用户、部署者 |
| [02 - 系统架构](02-architecture.md) | 各个组件怎样配合、启动和退出，数据怎样流动 | 框架维护者 |
| [03 - 插件开发](03-plugin-development.md) | 从第一条命令开始写插件，再加入会话、定时任务和测试 | 插件开发者 |
| [04 - Core 模块](04-core-modules.md) | `core/` 里每个模块做什么，彼此怎样配合 | 框架维护者 |
| [05 - API 参考](05-api-reference.md) | 查询 `PluginContext`、消息段、会话和插件入口的用法 | 插件开发者 |
| [06 - 配置详解](06-configuration.md) | 怎样修改配置和密钥、选择 AI 模型、保护网络，以及重载配置 | 部署者、管理员 |
| [07 - 高级主题](07-advanced.md) | 深入了解权限、后台任务、定时任务、插件间调用、性能和部署 | 高级开发者 |
| [08 - 消息流程](08-message-flow.md) | 跟着一条消息，看它怎样从接收走到回复 | 排障人员、框架维护者 |
| [09 - 插件使用手册](09-plugins.md) | 36 个内置插件的用途、命令、配置与数据，命令入口速查和定时任务总表 | 用户、管理员 |
| [Pendo Scriptable 小组件](pendo-scriptable-widget.md) | 怎样在 iPhone 上登录、安装脚本并设置小组件 | Pendo 用户 |
| [更新记录](../CHANGELOG.md) | 每个版本改了什么、会影响哪些功能、怎样升级，以及做过哪些验证 | 用户、维护者 |

---

## 📌 推荐阅读路线

| 任务 | 阅读顺序 |
| --- | --- |
| 部署私人实例 | [接入 OneBot 并验证回复](01-getting-started.md) → [配置凭据与插件](06-configuration.md) |
| 编写插件 | [注册一条命令](03-plugin-development.md) → [调用插件 API](05-api-reference.md) → [添加后台或定时任务](07-advanced.md) |
| 排查消息未回复 | [追踪事件](08-message-flow.md) → [定位负责的模块](04-core-modules.md) → [核对插件触发条件](09-plugins.md) |

## 🧩 核心插件文档

| 插件 | 使用说明 | 架构说明 |
|---|---|---|
| `xiaoqing_chat` | [README](../plugins/xiaoqing_chat/README.md) | [ARCHITECTURE](../plugins/xiaoqing_chat/ARCHITECTURE.md) |
| `xiaoqing_agent` | [README](../plugins/xiaoqing_agent/README.md) | 模块、运行限制和数据说明也在 README 里 |
| `xiaoqing_life` | [README](../plugins/xiaoqing_life/README.md) | [ARCHITECTURE](../plugins/xiaoqing_life/ARCHITECTURE.md)，设计取舍见 [DESIGN](../plugins/xiaoqing_life/DESIGN.md) |
| `xiaoqing_memory` | [README](../plugins/xiaoqing_memory/README.md) | [ARCHITECTURE](../plugins/xiaoqing_memory/ARCHITECTURE.md)，设计取舍见 [DESIGN](../plugins/xiaoqing_memory/DESIGN.md) |
| `xiaoqing_companion` | [README](../plugins/xiaoqing_companion/README.md) | [账本设计](../plugins/xiaoqing_companion/DESIGN.md) |
| `pendo` | [README](../plugins/pendo/README.md) | [ARCHITECTURE](../plugins/pendo/ARCHITECTURE.md) |

其他插件的说明都在各自目录的 `README.md` 中，你也可以从[插件使用手册](09-plugins.md)统一查找。

---

## 🏗️ 文档职责

更新文档时，先按内容找到对应位置：

| 要写的内容 | 放在哪里 |
| --- | --- |
| 安装步骤和第一次回复 | 根目录 README，更详细的内容放进手册 |
| 插件怎样使用和配置 | 插件 README |
| 代码怎样工作、数据由谁保存 | 架构文档 |
| 为什么这样设计 | 设计文档 |
| 版本变化和升级步骤 | 更新记录 |

手册以中文版为准。修改功能、部署步骤或接口时，也要更新对应的英文页。写完后，请核对：

- 命令、别名、权限和示例与插件的 `plugin.json` 一致。
- 默认值与配置示例和代码一致。

插件文档、验收指南和更新记录只有中文版。从英文手册链接到这些文档时，请注明它们是中文。

## 🧭 外部参考

- [OneBot 协议](https://onebot.dev/)
- [NapCatQQ](https://github.com/NapNeko/NapCatQQ)
- [APScheduler](https://apscheduler.readthedocs.io/)
- [FastAPI](https://fastapi.tiangolo.com/)
- [aiohttp](https://docs.aiohttp.org/)
- [Python asyncio](https://docs.python.org/3/library/asyncio.html)
