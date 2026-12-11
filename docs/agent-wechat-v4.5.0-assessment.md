# agent-wechat v4.5.0 兼容性与增强评估

2026-12-11 核对插件 `0.4.11` 与 Native `v4.4.0`、`v4.5.0`。`v4.5.0` 于北京时间 12 月 11 日发布，包含本插件使用的 `agent-wechat-native` daemon 镜像，支持 `linux/amd64` 和 `linux/arm64`。**对照 `/v1` HTTP 和 SSE 契约，现有插件功能无需为 v4.5.0 修改代码。升级的直接收益是 daemon 稳定性，最值得增补的功能是把摘要和选定附件保存为微信收藏笔记。** [插件版本](../metadata.yaml) · [发布说明](https://github.com/thisnick/agent-wechat/releases/tag/v4.5.0) · [公开镜像](https://github.com/thisnick/agent-wechat/pkgs/container/agent-wechat-native?tag=v4.5.0)

## 现有功能与部署

- OpenAPI 从 157 个操作增至 164 个，保留原有路由。新增 `GET /favorites/{id}/article`、`GET /favorites/{id}/channels/content`、`GET /favorites/{id}/items/{dataId}/media`、`GET /moments/{id}/article`、`POST /favorites/{id}/items/{dataId}/media-transfers`、`POST /media-tickets` 和 `POST /moment-notices/read`，均在 `/v1/accounts/{account}` 下。现有收藏和媒体接口扩展了请求或返回字段。插件依赖的消息和朋友圈发布、删除接口定义保持兼容。 [v4.4.0 OpenAPI](https://github.com/thisnick/agent-wechat/blob/v4.4.0/interfaces/http/openapi.json) · [v4.5.0 OpenAPI](https://github.com/thisnick/agent-wechat/blob/v4.5.0/interfaces/http/openapi.json)
- SSE 事件目录只新增 `moment_notice.read`。其 `origin` 表示本设备或其他设备触发，`upTo` 为已读时间边界，`updated` 为改动条数。插件现有分派会推进游标，保持聊天处理流程。 [v4.4.0 事件目录](https://github.com/thisnick/agent-wechat/blob/v4.4.0/interfaces/http/events.txt) · [v4.5.0 事件目录](https://github.com/thisnick/agent-wechat/blob/v4.5.0/interfaces/http/events.txt) · [插件 SSE 分派](../adapter.py#L1171)
- 桌面端公众号阅读器沿用聊天原消息的正文接口，插件自 Native v4.2.0 起已实现 `wechat_read_article`。`/capabilities` 新增群备注、保存到通讯录、群公告和邀请二维码声明，已有群管理工具可继续使用。收藏、朋友圈、折叠群与联系人界面的改进可直接在上游客户端使用。 [上游客户端改进](https://github.com/thisnick/agent-wechat/pull/1201) · [公众号工具](features.md#公众号正文读取native-v420) · [群管理](features.md#群搜索与群设置native-v410)
- Native 修复了退群同步可能阻塞消息投影的问题，改进了 SQLite WAL 锁和账号存储保留清理，并为 `wx daemon doctor` 增加只读存储清理预览。README 和部署示例目前推荐 v4.1.0，插件元数据推荐 v4.2.0，朋友圈原生卡片要求 v4.4.0。可先用已有账号验证 v4.5.0 的登录态、SSE 续接、收发与回执，再统一推荐版本。 [投影修复](https://github.com/thisnick/agent-wechat/pull/1215) · [WAL 修复](https://github.com/thisnick/agent-wechat/pull/1213) · [保留清理](https://github.com/thisnick/agent-wechat/pull/1218) · [存储预览](https://github.com/thisnick/agent-wechat/pull/1220) · [README](../README.md#L35) · [部署示例](deployment.md#L90) · [插件元数据](../metadata.yaml#L26) · [朋友圈文档](features.md#发布和删除朋友圈native-v430)

## 可增补的功能

插件已实现管理员私聊创建收藏笔记和按编号取回。以下记录保留 v4.5.0 发布时的能力核对和范围判断。 [收藏笔记用法](features.md#微信收藏笔记native-v450)

1. **微信收藏笔记。** v4.4.0 已能创建和编辑纯文本笔记。v4.5.0 支持按顺序组合正文、图片、视频和文件，可直接引用原聊天消息中的媒体。可先支持管理员在私聊明确要求收藏当前引用的消息或生成的摘要。创建和编辑需要 Native `admin` 权限。提交前需核对消息归属与撤回，创建结果不明确时保留待核查状态，避免重复创建笔记。附件列表和下载可后续按需接入现有媒体流程。 [v4.4.0 发布说明](https://github.com/thisnick/agent-wechat/releases/tag/v4.4.0) · [富文本收藏笔记](https://github.com/thisnick/agent-wechat/pull/1202) · [收藏附件下载](https://github.com/thisnick/agent-wechat/pull/1206) · [v4.5.0 OpenAPI](https://github.com/thisnick/agent-wechat/blob/v4.5.0/interfaces/http/openapi.json)
2. **朋友圈通知与正文读取。** 已有朋友圈发布和删除可扩展为管理员私聊查询点赞、评论、回复和提及。通知列表和通知增删事件在 v4.4.0 已可使用，v4.5.0 增加跨设备标已读。标已读接口要求 `read-state` scope，插件可在用户明确要求时调用。v4.5.0 也可按朋友圈或收藏记录 ID 读取公众号 Markdown，适合在支持这两种来源查询后复用现有受限正文输出。 [现有朋友圈功能](features.md#发布和删除朋友圈native-v430) · [通知事件](https://github.com/thisnick/agent-wechat/pull/1156) · [v4.5.0 发布说明](https://github.com/thisnick/agent-wechat/releases/tag/v4.5.0) · [v4.5.0 OpenAPI](https://github.com/thisnick/agent-wechat/blob/v4.5.0/interfaces/http/openapi.json)
3. **媒体流按需接入。** 短期媒体票据和 `Range` 支持主要服务视频号与朋友圈在线播放、大文件分段下载。可在插件出现相应播放或导出需求时接入，现有聊天附件处理可沿用有大小上限的服务端下载。 [上游媒体实现](https://github.com/thisnick/agent-wechat/pull/1201) · [插件媒体任务](../adapter.py#L781)

## 验证

Native 客户端、适配器、朋友圈、公众号工具及群管理测试共 330 项通过。另用 HTTP SSE 模拟连续发送 `moment_notice.read` 和 `message.committed`，确认两个事件各自推进游标，仅普通聊天消息进入 AstrBot。实际 daemon 升级和真实微信账号收发待验证。
