# WeChat Native

> [!CAUTION]
> **微信封号警告｜请立即停用本插件，并停止独立运行的 `agent-wechat-native` 服务。**
>
> 2026 年 12 月 27 日，[用户报告微信账号被封禁](https://github.com/neozhu/astrbot-plugin-wechat-native/issues/50)，[插件维护者也确认自己的小号在同一时段被封控](https://github.com/neozhu/astrbot-plugin-wechat-native/issues/50#issuecomment-8122412349)。
>
> **目前没有证据表明此次微信风控由本插件自身的安全漏洞引发。** 本插件通过 API 对接 AstrBot 与 `agent-wechat-native`，微信登录和协议通信由后者负责。具体触发原因尚未确认。
>
> **请暂停安装和扫码登录，严禁使用主力或重要微信号。** 小号也有封号风险。仅禁用 AstrBot 插件不会停止底层服务。
>
> **待新版 `agent-wechat-native` 发布并确认此次风控问题已解决后，我们会在本页和 [Issue #50](https://github.com/neozhu/astrbot-plugin-wechat-native/issues/50) 通知大家。** 在此之前，请勿恢复使用。

**让个人微信连接 AI，打造属于你的智能微信助手。**

WeChat Native 是 AstrBot 的个人微信适配器。它通过 agent-wechat-native 的 `/v1` API 接入私聊和群聊，无需额外部署 Bridge 服务。你可以沿用 AstrBot 的 AI 模型、Agent、MCP 和插件，在微信里提问、处理文件或调用工具。

[安装与配置](#安装与配置) · [Docker 部署](docs/deployment.md) · [功能使用指南](docs/features.md)

![个人微信经 agent-wechat-native 和 wechat-native-plugin 接入 AstrBot AI 生态。图中展示核心价值、六种应用场景，以及通过 MCP 查询 ERP、CRM 和工单系统的企业示例](https://github.com/neozhu/astrbot-plugin-wechat-native/blob/main/docs/wechat-native-ecosystem.png?raw=true)

## 在微信里能做什么

- **智能问答**。私聊发一句「这几款产品有什么区别？」或在群里 @ 机器人提问，让 AI 解答问题、查询信息或接着聊。
- **个人助理**。接入日历和资讯工具后，在微信里查日程、设置提醒，或让助手把关注的资讯发给你。
- **群聊助手**。@ 机器人说「总结群聊」，整理讨论要点和待办。还能查看发言排行、发起原生接龙和统计报名。[群聊摘要](docs/features.md#群聊摘要) · [发言排行](docs/features.md#谁最能聊) · [微信群接龙](docs/features.md#微信群接龙)
- **多模态交互**。发张截图问「这个报错什么意思？」，发条语音提问，或引用 PDF 请机器人提取要点。[微信相册收发](docs/features.md#微信相册收发) · [媒体读取](docs/features.md#图片识别) · [微信语音收发](docs/features.md#微信语音收发)
- **智能客服**。接入业务资料或查询工具，让机器人回答常见问题、解释服务流程和处理业务咨询。
- **企业应用与自动化**。通过 AstrBot 中已授权的 MCP 工具连接 ERP、CRM 和工单系统，在微信里查库存、订单发货状态、客户跟进记录和工单进度。也可结合 Agent 和插件触发业务工作流。

日程提醒、资讯推送、业务查询和工作流依赖相应的 AstrBot 工具或插件。图片和表情识别需要视觉模型，语音识别和语音回复分别需要 STT 和 TTS。[机器人配置](docs/configuration.md)

## 功能概览

- **原生微信交互**。支持私聊和群聊、原生引用回复和拍一拍。可收发图片和语音、读取 PDF、发送原生视频，并在开启后读取和发送原生表情。[消息引用](docs/features.md#消息引用回复) · [视频发送](docs/features.md#微信原生视频发送) · [原生表情](docs/features.md#原生表情native-v240)
- **位置、群置顶和语音转写**。Native v4.15.0 起可按需启用[位置卡片和微信语音转写](docs/features.md#静态位置与语音转写native-v4150)。在[群聊管理](docs/features.md#面板群聊管理)中可查看群消息置顶，群主还可设置管理员和入群审批。
- **聊天查询与管理**。查当前聊天的历史、群资料和成员。开启对应功能并授权后，可改群名、调整机器人群昵称、撤回自身消息或处理好友申请。[当前聊天工具](docs/features.md#当前聊天工具native-v151) · [好友管理](docs/features.md#微信好友管理native-v271)
- **联系人与群管理**。使用 Native v4.1.0 或更新版本时，管理员可以在私聊用拼音找联系人和群、查看或编辑联系人标签。获授权的用户还可以管理当前群的备注、通讯录状态和公告，管理员可用 `/群邀请二维码` 获取当前群的邀请图片。[联系人标签与搜索](docs/features.md#联系人标签与拼音搜索native-v410) · [群搜索与设置](docs/features.md#群搜索与群设置native-v410)
- **音乐卡片**。按歌名点歌、选歌并分享可播放的卡片，需要配合支持 AstrBot `Music` 组件的第三方音乐插件。已有歌曲页链接时，可直接用内置工具分享。[音乐卡片配置](docs/features.md#配合点歌插件发送音乐卡片)
- **朋友圈**。Native v4.3.0 起，管理员可在私聊用自然语言发布和删除朋友圈，也可授权定时发布。Native v4.4.0 起，引用网页或公众号文章可发布原生卡片。[发布和删除朋友圈](docs/features.md#发布和删除朋友圈native-v430)
- **微信账号管理**。在面板扫码登录。Native v4.10.0 起，可管理[个人资料、头像、朋友圈封面和个人二维码](docs/features.md#微信账号管理native-v4100)。在同一账号下还能[查找好友、批量整理标签和处理好友申请](docs/features.md#面板联系人管理)。
- **[微信附件库](docs/features.md#微信附件库)**。AstrBot 管理员可在私聊或群聊引用保存文件、图片、视频、语音、文字或合并转发的聊天记录（群聊须真实 @机器人），或在面板上传资料。按目录授权后，用户可在当前私聊或群聊中检索并索取原件。默认关闭。
- **公众号阅读**。引用多图文卡片说「总结第二篇文章」。选择次条文章需要 Native v4.17.0 或更新版本。[公众号正文读取](docs/features.md#公众号正文读取native-v420)
- **微信收藏笔记**。Native v4.5.0 起，管理员可把摘要和一张引用图片或一个引用文件保存到机器人的微信收藏，随后在同一私聊按编号取回正文和原附件。v4.17.0 起可按关键词搜索这些笔记，并筛选星标状态。[微信收藏笔记](docs/features.md#微信收藏笔记native-v450)
- **回复范围和权限**。设置私聊与群聊白名单、独立会话和群聊触发模式。群聊默认使用真实 @ 触发模式，也可开启群红包暖场。[回复规则](docs/configuration.md#回复规则)
- **连接和运行状态**。支持断线自动重连、持久化消息去重和静默循环保护。管理员可在面板扫码登录、查看消息与 Token 统计，也可把断线通知绑定到 Telegram、QQ 或其他已接入 AstrBot 的平台。[运维说明](docs/operations.md) · [循环保护](docs/features.md#自动回复循环保护)

![WeChat Native 面板「附件管理」页签，展示资料目录三档权限、配额用量、附件列表与详情编辑区](https://github.com/neozhu/astrbot-plugin-wechat-native/blob/main/docs/attachment-panel.png?raw=true)

## 安装与配置

> [!CAUTION]
> **存在微信封号风险，请暂停部署和扫码登录。** 以下步骤仅供参考，所列版本不保证账号安全。

运行环境为 AstrBot `>=4.29.3,<5`、Python `3.12+` 和已登录微信的 agent-wechat-native。[同机 Docker 部署](docs/deployment.md) · [Native v4.18.0 发布说明](https://github.com/thisnick/agent-wechat/releases/tag/v4.18.0)

1. 在 AstrBot 的 **插件管理 → 从链接安装** 中，输入插件仓库地址。[https://github.com/neozhu/astrbot-plugin-wechat-native](https://github.com/neozhu/astrbot-plugin-wechat-native)
2. 打开 **机器人 → 新增机器人 → WeChat Native**，填写 Native 服务地址、账号 ID 和 Token。[连接参数](docs/configuration.md#连接信息)
3. 为机器人选择含有可用模型的 AstrBot 配置文件，启用机器人。
4. 在微信里发一条私聊消息，再在已允许的群里真正 @ 机器人，确认收到回复。

仅接入有权操作的微信账号。

## 系统架构

[![WeChat Native 系统架构。图中展示微信客户端、Native 守护进程和 AstrBot 插件的消息收发，以及 SQLite、Plugin KV、管理面板和告警。](https://github.com/neozhu/astrbot-plugin-wechat-native/blob/main/docs/wechat-native-system-architecture.png?raw=true)](docs/wechat-native-system-architecture.png)

[架构说明](docs/architecture.md)

## 详细文档

- [私聊和群聊工具推荐](docs/features.md#私聊和群聊工具推荐)按客服、个人助理、工作群、兴趣群和群管理等场景列出人格工具与机器人开关。
- [Docker 部署](docs/deployment.md)提供 Compose 配置、扫码登录和管理 Token 签发步骤。
- [HTTPS 与私有 CA 部署](docs/deployment.md#https-与私有-ca-部署)介绍证书签发、Nginx 反向代理、容器挂载和连接验证。
- [机器人配置](docs/configuration.md)列出连接参数、回复策略、聊天工具和语音服务配置。
- [功能使用指南](docs/features.md)提供功能说明、对话示例和权限要求。
- [常见问题](docs/operations.md#常见问题)涵盖连接失败、消息未回复和发送状态待核对。[运维说明](docs/operations.md)
- [开发与发布](docs/development.md)包含测试命令、协议参考和源码包发布流程。

本项目采用 [MIT 许可证](LICENSE)。
