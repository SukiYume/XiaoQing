<h1 align="center">XiaoQingBot · 小青</h1>

<p align="center">
  <img src="docs/assets/xiaoqing-full-body.png" alt="小青抱着观测笔记向读者挥手" width="240">
</p>

<p align="center">
  <strong>快逃科学技术研究院的多通道助手</strong><br>
  会聊天、记事、查论文和管日程，装上插件还能学会更多事。
</p>

<p align="center">
  <a href="https://github.com/SukiYume/XiaoQing/actions/workflows/tests.yml"><img alt="测试状态" src="https://github.com/SukiYume/XiaoQing/actions/workflows/tests.yml/badge.svg"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white">
  <a href="https://onebot.dev/"><img alt="OneBot v11" src="https://img.shields.io/badge/OneBot-v11-black"></a>
  <a href="LICENSE"><img alt="MIT 许可证" src="https://img.shields.io/badge/License-MIT-green"></a>
</p>

<p align="center">
  <a href="#项目简介">项目简介</a> · <a href="#快速开始">快速开始</a> · <a href="#配置与维护">配置与维护</a> · <a href="#开发与文档">开发与文档</a> · <a href="https://paris.escape.ac.cn/note/XiaoQing/">在线手册</a> · <a href="README.en.md">English</a>
</p>

---

## 项目简介

小青可以通过 QQ、Telegram 或自定义 HTTP / WebSocket 客户端和你聊天。她看得懂图片，也会记住聊过的事，还能帮你查论文、记待办和管理日程。这些功能都由插件提供，仓库里有 36 个插件，其中 `example_source` 是给开发者参考的示例，默认不加载。

每个通道都可以单独运行。用 `/link` 认领账号后，各端共享私聊记忆和主账号权限。即时回复回到发起端，个人定时推送发往签发认领码的主账号。副账号已有个人数据时，先核对清单，再使用 `/link <code> --merge` 确认合并。详见[多通道配置与认领](docs/06-configuration.md)。

在 `ai.models` 统一定义模型，在 `ai.chains` 复用主备顺序，各插件按名称选择。详见 [AI 配置](docs/06-configuration.md#aivlm-注册表)和[通道开发](docs/02-architecture.md#开发新通道)。

```mermaid
flowchart LR
    A["QQ / Telegram / HTTP / WS"] --> B["通道适配器"]
    B --> C["XiaoQing Core 选择插件"]
    C --> D["插件处理"]
    D --> E["原通道回信"]
```

| 你想做的事 | 从这里开始 |
| --- | --- |
| 和小青聊天，调整她的人设和记忆 | [聊天](plugins/xiaoqing_chat/README.md) · [长期记忆](plugins/xiaoqing_memory/README.md) |
| 让小青替你执行命令、使用工具 | [Agent](plugins/xiaoqing_agent/README.md)。它按你本人的权限调用工具，示例配置默认关闭 |
| 管理日程、待办、笔记和账目 | [Pendo](plugins/pendo/README.md) · [iPhone 小组件](docs/pendo-scriptable-widget.md) |
| 查天文资料、订阅内容、管理服务器或玩游戏 | [插件使用手册](docs/09-plugins.md) |
| 查看小青角色设定、Live2D 模型与桌宠 | [角色设计与 Live2D](docs/character-design/README.md) · [设定图册](docs/character-design/reference/README.md) |

> [!WARNING]
> 插件与小青运行在同一个进程里，拥有相同的系统权限。请只安装你信任并检查过的插件，并把小青放在个人电脑、可信内网或有反向代理保护的私人服务器上。

## 快速开始

下面先让小青在本机回复第一条消息。这一步不需要 AI 密钥，所以出问题时，你可以专心检查 OneBot 的连接。

以下步骤以 QQ 为例。请准备好 Python 3.11 或更高版本，以及一个 OneBot v11 实现，例如 [NapCatQQ](https://github.com/NapNeko/NapCatQQ)。以下步骤假设它和小青在同一台机器上。

### 1. 安装并创建配置

在 Git Bash、macOS 或 Linux 终端中运行：

```bash
git clone https://github.com/SukiYume/XiaoQing.git
cd XiaoQing
python -m pip install -r requirements.txt
cp config/config.json.example config/config.json
cp config/secrets.json.example config/secrets.json
```

### 2. 填写配置

1. 打开 `config/config.json`，把 `channels.qq.default_group_ids` 改成 `[]`。定时任务没有单独指定群时，会发到这里列出的群。测试通过后，你可以再填入自己的群号。
2. 打开 `config/secrets.json`，把 `channels.qq.inbound_token` 改成一段随机字符串，再将完整账号（如 `qq:123456789`）填进 `admin_user_ids`。

已有数据的实例请在启动前完成[离线地址迁移](docs/06-configuration.md#地址格式和已有实例升级)。

### 3. 连接 OneBot

1. **让小青能发消息**：启用 OneBot 的 HTTP API，监听 `127.0.0.1:11001`。如果你给它设了 access token，请在 `config/secrets.json` 的 `channels.qq.onebot_token` 里填入相同的值。
2. **让小青能收消息**：在 OneBot 的 HTTP 事件上报中填写 `http://127.0.0.1:12000/event`，并添加请求头 `Authorization: Bearer <inbound_token>`。把 `<inbound_token>` 换成上一步设置的字符串。

### 4. 启动并测试

先启动 OneBot，再从仓库根目录启动小青：

```bash
python main.py
```

在 QQ 私聊里给小青发送 `/echo 你好`。收到 `你好`，说明收消息、处理命令和发回复都正常。

接着可以发送 `/plugins` 查看已加载的插件，或发送 `/help pendo` 看看怎么管理日程。想和小青聊天，还要[配置 AI 模型和密钥](docs/01-getting-started.md#ai-插件配置)。没有收到回复时，请按[常见问题](docs/01-getting-started.md#常见问题)逐项检查。

## 配置与维护

| 位置 | 里面有什么 |
| --- | --- |
| `config/config.json` | 连接地址、命令前缀、默认群、日志、模型路由和插件设置 |
| `config/secrets.json` | 收发消息用的 token、跨通道管理员账号和各项服务的密钥 |
| `data/<插件名>/` | 插件默认在这里保存数据。迁移或备份前，请先看对应插件的说明 |
| `logs/xiaoqing.log` | 默认的运行日志。报错回复里有请求 ID 时，可以用它找到对应记录 |

从源码启动时，小青默认从仓库根目录读取配置。安装 wheel 后，运行 `xiaoqing` 会使用当前目录，`xiaoqing --root <目录>` 则使用你指定的目录。

手动编辑配置或密钥后，重启 XiaoQing 以加载新值。Windows 运行方式和配置校验见[配置详解](docs/06-configuration.md)。

## 开发与文档

| 你想做的事 | 文档 |
| --- | --- |
| 写一个插件 | 先按[插件开发指南](docs/03-plugin-development.md)写出第一条命令，再查 [API 参考](docs/05-api-reference.md) |
| 了解内部怎样工作 | [系统架构](docs/02-architecture.md) · [消息流程](docs/08-message-flow.md) |
| 查找其他主题 | [文档目录](docs/README.md) |
| 升级到新版本 | [升级须知与数据检查](CHANGELOG.md#升级须知与数据检查)与[插件契约与结构变更](CHANGELOG.md#插件契约与结构变更) |

修改消息处理代码后，从仓库根目录运行下面的测试：

```bash
python -m pytest -q tests/integration/test_message_flow.py
```

部署前运行 `python scripts/run_command_matrix.py`，验证私聊和群聊命令。运行 `python scripts/run_core_pressure.py` 可检查本机入站服务在过载后的恢复。

## 许可证

XiaoQingBot 使用 [MIT 许可证](LICENSE)。

---

<p align="center"><sub>XiaoQingBot · 在 QQ 里聊天、记事，也一起看看星空</sub></p>
