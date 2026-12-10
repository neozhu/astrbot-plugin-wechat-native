# agent-wechat v4.4.0 与插件 0.4.10 兼容性核对

2026-12-10 核对插件 `0.4.10` 当前工作区与 Native `v4.3.0`、`v4.4.0`。**从 v4.3.0 升到 v4.4.0，现有功能无需修改插件代码。** OpenAPI 从 156 个操作增至 157 个，没有删除操作，唯一新增路由为 `PUT /v1/accounts/{account}/favorites/{id}/note`。需要留意通话记录可能计入面板的私聊收消息统计。 [插件版本](../metadata.yaml) · [v4.3.0 OpenAPI](https://github.com/thisnick/agent-wechat/blob/v4.3.0/interfaces/http/openapi.json) · [v4.4.0 OpenAPI](https://github.com/thisnick/agent-wechat/blob/v4.4.0/interfaces/http/openapi.json) · [上游变更日志](https://github.com/thisnick/agent-wechat/blob/v4.4.0/packages/cli/CHANGELOG.md#440)

## SSE 与通话记录

- **联系人和诊断事件。** Native 用 `contact.updated` 取代 `contacts.updated`，旧游标重放仍可能收到旧名称。部分诊断事件退出 SSE，元数据操作的 `operation.updated` 只发送终态。插件未依赖这些事件，收到它们会推进游标。`message.updated` 新增支付状态变化、语音录制完成和合并转发展开原因，插件仍只用 `file_upload_completed` 触发文件处理。 [插件 SSE 分派](../adapter.py#L1180) · [事件目录](https://github.com/thisnick/agent-wechat/blob/v4.4.0/interfaces/http/events.txt) · [事件变更 #1164](https://github.com/thisnick/agent-wechat/pull/1164) · [诊断事件调整 #1159](https://github.com/thisnick/agent-wechat/pull/1159) · [诊断事件调整 #1180](https://github.com/thisnick/agent-wechat/pull/1180)
- **私聊通话记录。** Native 现在会为部分语音和视频通话记录发出 `message.committed`，消息类型为 `50`。插件会读回消息、登记为忽略并推进游标，不会唤醒 AstrBot 或自动回复。实时收到的入站记录会计入面板的私聊收消息数，查询聊天历史时会显示为 `[媒体消息]`。 [上游通话记录 #1160](https://github.com/thisnick/agent-wechat/pull/1160) · [插件消息分类](../adapter.py#L317) · [插件消息登记](../adapter.py#L1280) · [统计写入](../state.py#L691) · [历史工具](../history_tools.py#L196)

## 朋友圈与收藏

插件后续已支持将私聊引用的网页和公众号文章发布为原生卡片。 [朋友圈用法](features.md#发布和删除朋友圈native-v430)

- **现有发布与删除。** 上游保留纯文本、图片和视频的请求格式，发布、删除和查询操作回执的接口定义相同。核对时插件将引用的链接卡片转为文字，升级 Native 后可以沿用原请求。视频号动态和直播、LiteApp 页面及收藏笔记仍需插件增加相应的发布入口。 [插件接口](../native_client.py#L1239) · [上游富内容 #1169](https://github.com/thisnick/agent-wechat/pull/1169)
- **新增能力。** 点赞、评论、回复和提及新增 `moment_notice.committed`，相关通知被移除时有 `moment_notice.removed`。朋友圈分享卡片只提供封面缩略图，`full` 字段表明完整媒体是否可用。收藏增加纯文本笔记的创建和编辑。当前插件没有使用这些接口或通知。 [朋友圈通知 #1156](https://github.com/thisnick/agent-wechat/pull/1156) · [封面缩略图 #1158](https://github.com/thisnick/agent-wechat/pull/1158) · [创建收藏笔记 #1167](https://github.com/thisnick/agent-wechat/pull/1167) · [编辑收藏笔记 #1186](https://github.com/thisnick/agent-wechat/pull/1186)

## 部署与验证

`ghcr.io/thisnick/agent-wechat-native:v4.4.0` 已发布，包含 `linux/amd64` 和 `linux/arm64`。若将它作为项目推荐版本，需同步 README、Docker Compose 示例和插件元数据。目前前两处使用 v4.1.0，元数据推荐 v4.2.0，朋友圈功能文档要求 v4.3.0 或更新。 [公开镜像](https://github.com/thisnick/agent-wechat/pkgs/container/agent-wechat-native?tag=v4.4.0) · [README](../README.md#L35) · [部署示例](deployment.md#L90) · [插件元数据](../metadata.yaml) · [朋友圈功能](features.md#L28)

本地运行朋友圈、Native 客户端、适配器和好友请求测试，280 项通过。插件公开纯文本朋友圈的请求通过两个版本的 OpenAPI 请求结构校验。另用模拟 SSE 验证旧版和新版联系人事件、通话记录、录音完成事件及普通消息连续到达时，只有普通消息进入 AstrBot 队列，游标推进到最后一条。实际 daemon 升级、登录和收发仍待真实微信账号验证。
