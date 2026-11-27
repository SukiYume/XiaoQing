# 📚 XiaoQingBot 文档目录

中文 | [English](en/README.md)

本目录保存 XiaoQingBot 项目手册。
文档按“认识项目 → 启动服务 → 理解架构 → 开发插件 → 查询接口与配置 → 深入运行机制 → 使用插件”的顺序组织。

---

## 📚 主题索引

| 文档 | 主要职责 | 目标读者 |
|---|---|---|
| [00 - 项目概览](00-overview.md) | 项目定位、能力边界、核心概念和目录结构 | 所有读者 |
| [01 - 快速开始](01-getting-started.md) | 安装、配置、OneBot 接入、启动和首次验证 | 新用户、部署者 |
| [02 - 系统架构](02-architecture.md) | 运行时组件、服务边界、生命周期和数据流 | 框架维护者 |
| [03 - 插件开发](03-plugin-development.md) | Manifest、入口、上下文、会话、调度和测试 | 插件开发者 |
| [04 - Core 模块](04-core-modules.md) | `core/` 模块职责与协作关系 | 框架维护者 |
| [05 - API 参考](05-api-reference.md) | PluginContext、消息段、会话和插件入口签名 | 插件开发者 |
| [06 - 配置详解](06-configuration.md) | 配置字段、secrets、AI 路由、网络安全和热重载 | 部署者、管理员 |
| [07 - 高级主题](07-advanced.md) | 权限模型、后台任务、调度、服务能力、性能和部署模式 | 高级开发者 |
| [08 - 消息流程](08-message-flow.md) | OneBot 事件从接收到回复的完整路径 | 排障人员、框架维护者 |
| [09 - 插件使用手册](09-plugins.md) | 36 个内置插件的用途、命令、配置与数据，命令入口速查和定时任务总表 | 用户、管理员 |
| [Pendo Scriptable 小组件](pendo-scriptable-widget.md) | iPhone 小组件鉴权、脚本和设置步骤 | Pendo 用户 |
| [更新记录](../CHANGELOG.md) | 各版本的功能变化、影响范围和验证结果 | 用户、维护者 |

---

## 📌 推荐阅读路线

### 第一次运行

1. 阅读 [项目概览](00-overview.md)，了解 OneBot、Core、插件和数据目录。
2. 按 [快速开始](01-getting-started.md) 完成安装、配置、接入和启动。
3. 通过 [配置详解](06-configuration.md) 完成生产参数与 secrets 设置。
4. 在 [插件使用手册](09-plugins.md) 选择功能，并进入对应插件 README。

### 开发插件

1. 按 [插件开发](03-plugin-development.md) 创建 Manifest 和入口。
2. 通过 [API 参考](05-api-reference.md) 查询公开接口。
3. 通过 [高级主题](07-advanced.md) 接入后台任务、调度和声明式服务。
4. 通过 [Core 模块](04-core-modules.md) 理解框架实现边界。

### 排查消息链路

1. 通过 [消息流程](08-message-flow.md) 定位当前处理阶段。
2. 通过 [系统架构](02-architecture.md) 找到负责该阶段的组件。
3. 通过 [配置详解](06-configuration.md) 核对连接、权限、路由和执行限制。
4. 通过插件 README 核对插件自己的触发条件与依赖。

---

## 🧩 核心插件文档

| 插件 | 使用说明 | 架构说明 |
|---|---|---|
| `xiaoqing_chat` | [README](../plugins/xiaoqing_chat/README.md) | [ARCHITECTURE](../plugins/xiaoqing_chat/ARCHITECTURE.md) |
| `xiaoqing_agent` | [README](../plugins/xiaoqing_agent/README.md) | README 内含模块结构、运行边界与数据说明 |
| `xiaoqing_life` | [README](../plugins/xiaoqing_life/README.md) | [ARCHITECTURE](../plugins/xiaoqing_life/ARCHITECTURE.md)，设计取舍见 [DESIGN](../plugins/xiaoqing_life/DESIGN.md) |
| `xiaoqing_memory` | [README](../plugins/xiaoqing_memory/README.md) | [ARCHITECTURE](../plugins/xiaoqing_memory/ARCHITECTURE.md)，设计取舍见 [DESIGN](../plugins/xiaoqing_memory/DESIGN.md) |
| `xiaoqing_companion` | [README](../plugins/xiaoqing_companion/README.md) | README 内含账本结构、服务约定与数据说明 |
| `pendo` | [README](../plugins/pendo/README.md) | [ARCHITECTURE](../plugins/pendo/ARCHITECTURE.md) |

其他插件均在各自目录提供 `README.md`。
[插件使用手册](09-plugins.md) 提供统一入口。

---

## 🏗️ 文档职责

- `docs/` 保存完整中文手册，`docs/en/` 保存完整英文手册；两套手册使用对应的普通文件名，通过页首链接切换语言。
- 中文文档是权威维护版本。修改手册中的功能、命令、参数、默认值、权限或部署步骤时，在同一变更中同步英文版本。
- 根目录 README 保留中英两版，提供项目入口和最短启动路径。README 只留上手必需的步骤、结论和链接，可以与手册重复；手册必须完备，README 里的每一项在手册里都有完整说明。
- 插件说明、测试验收指南、维护约定和 Changelog 统一维护中文版本，英文手册中的相关链接标注为 Chinese。
- `docs/00-09` 分别维护一个明确主题。系统架构（02）讲 Core 的组件，以及小青五个基础插件之间的分工、服务和数据归属；各插件怎么开启、有哪些命令和配置、具体怎么表现，写在插件使用手册（09）和插件自己的文档里。
- 插件 README 面向插件用户和部署者。
- 插件 ARCHITECTURE 面向插件维护者。
- 插件 DESIGN 说明设计取舍。
- 命令 Manifest 定义运行时帮助、权限、场景和样例。维护者在 Manifest 中声明权限。Core 统一检查权限。
- 所有 README、ARCHITECTURE、DESIGN 和 `docs/` 页面只描述当前能力、使用方法和运行契约；版本变化、一次性迁移与发布验证统一写入 Changelog。
- Changelog 记录版本变化与验证结果。

文档中的命令、字段、默认值和路径以代码、配置示例、Manifest 和测试契约为依据。

---

## 🧭 外部参考

- [OneBot 协议](https://onebot.dev/)
- [NapCatQQ](https://github.com/NapNeko/NapCatQQ)
- [APScheduler](https://apscheduler.readthedocs.io/)
- [FastAPI](https://fastapi.tiangolo.com/)
- [aiohttp](https://docs.aiohttp.org/)
- [Python asyncio](https://docs.python.org/3/library/asyncio.html)
