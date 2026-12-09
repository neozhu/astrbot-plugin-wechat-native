# Native v4.0.0-beta.0 适配核查

> 本文保留适配前的核查结果和计划。beta.0、beta.1 的实际变更和正式版验收项见 [Native v4.0.0 适配记录](native-v4.0.0-adaptation.md)。

核查日期：2026-12-06。上游固定为 `thisnick/agent-wechat` 的 `v4.0.0-beta.0`（`f07f7bbf18b33d79c443c0c95f73d0735c102a40`）。本项目当前推荐版本是 `v3.9.0`，因此以 `v3.9.0 → v4.0.0-beta.0` 为主要比较范围，并检查 `v3.10.0` 和旧版 `v2.7.1` 的兼容接口。此次只做源码、接口与发布产物研究，没有运行 beta Daemon 或连接真实微信账号。[本项目版本声明](../README.md)、[上游发布标签](https://github.com/thisnick/agent-wechat/releases/tag/v4.0.0-beta.0)

## 结论与优先级

**等 Native `v4.0.0` 正式发布后再开始适配。** 开工时先按正式版的发布说明和接口快照复核本笔记，再用测试账号验收正式版。

**基于 beta 的核查，升级前优先迁移面板登录的三处旧路由，并处理新增字段导致历史读取超限的问题。** 结构化读取合并聊天记录和批量下载可以单独安排。[上游 HTTP 路由表](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/interfaces/http/routes.txt)、[当前登录客户端及 JSON 限制](../native_client.py)、[当前消息准入](../adapter.py)

| 优先级 | 我们需要做什么 | 原因与边界 |
| --- | --- | --- |
| 必须 | `start_login` 改用 `POST /auth/login`；`login_status` 改用 `GET /operations/{id}`；`login_qr` 改用 `GET /operations/{id}/qr`。同步更新登录测试的路径断言。 | 当前三处均调用 `/login-attempts`，beta 已删除，返回 404。请求体、202/200 状态、Operation 身份校验和 QR generation 可保持现有实现。 |
| 建议同批 | 补齐当前会调用到的稳定、安全错误码及回归场景。 | 新的 503、409、502 错误仍能被现有异常流程接住，但未列入 `_SAFE_CODES` 的代码会统一变成 `request_failed`，损失诊断信息。不要因此自动重发不确定的写操作。 |
| 兼容验证 | 图片上传时切换登录身份，确认保持 `needs_review`，只查原 Job，不创建新发送。 | beta 在图片 CDN 上传/读回期间释放账号锁，并重新检查授权。现有 `_send_media` 已把 `needs_review` 当成终态，预期无需改变发送流程。 |
| 兼容修复/验证 | 处理包含多份长合并记录的历史/搜索响应超过客户端 JSON 大小上限。 | mock 已证明新增字段可使原本成功的 5 条历史变为 502；当前 `_read_json` 限制为 1 MiB。需要保留体积限制的有界方案，并用上游 fixture 确认单消息上界。 |
| 可选功能 | 结构化读取合并聊天记录 `chatHistory`，之后再考虑条目内图片、视频和文件。 | 当前 `_classify` 不直接响应 `49/19` 和 `49/40`；已有的“引用合并记录 + 真正 @”通过正文读取，必须保留。新增条目字段不会自动进入模型。 |
| 可选功能 | 多消息批量下载 `/downloads`。 | 本插件现有单消息媒体流程可继续使用，无需迁移为 ZIP 下载；未来有明确导出需求再接入。 |
| 文档 | 兼容补丁验收后再更新推荐版本及部署示例。 | beta 为预发布版本，现有生产推荐不应仅凭静态研究直接替换。 |

上述判断对应：[路由删除提交](https://github.com/thisnick/agent-wechat/commit/307a32a)、[错误映射源码](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/packages/native-client-rust/crates/wechat-api/src/error_map.rs)、[图片上传授权检查](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/packages/native-client-rust/crates/wechat-core/src/media_send.rs)、[本地错误白名单与发送轮询](../native_client.py)、[本地准入规则](../adapter.py)。

## 必须修改：旧登录别名被删除

beta 删除了 9 个 HTTP method/path 组合。我们实际命中的为以下三项；`/access-tokens`、`/event-log` 和取消登录旧别名目前没有调用点，不需要为这次升级新增逻辑。[删除提交](https://github.com/thisnick/agent-wechat/commit/307a32a)、[本地 HTTP 客户端](../native_client.py)

| 当前调用 | 改用 |
| --- | --- |
| `POST /v1/accounts/{account}/login-attempts` | `POST /v1/accounts/{account}/auth/login` |
| `GET /v1/accounts/{account}/login-attempts/{id}` | `GET /v1/accounts/{account}/operations/{id}` |
| `GET /v1/accounts/{account}/login-attempts/{id}/qr?generation=N` | `GET /v1/accounts/{account}/operations/{id}/qr?generation=N` |

这些正式路由在 `v2.7.1`、`v3.9.0` 和 `v3.10.0` 中已经存在，所以可以直接切换，不需要通过 404 探测版本、维护双实现或改变凭据权限。创建登录仍使用 `LoginRequest`、返回 202 `NativeOperation`；查询返回 200；二维码仍接受 generation、返回 PNG。保留现有幂等键、账号/Operation 身份校验、QR 代际校验和 Dashboard 管理员认证。[v2.7.1 接口](https://github.com/thisnick/agent-wechat/blob/v2.7.1/interfaces/http/openapi.json)、[v3.9.0 接口](https://github.com/thisnick/agent-wechat/blob/v3.9.0/interfaces/http/openapi.json)、[beta 接口](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/interfaces/http/openapi.json)、[登录协调逻辑](../login_session.py)

## 建议修改：保留新的安全错误码

当前 `NativeAPIError` 保留 HTTP status，但只允许 `_SAFE_CODES` 中的字符串进入错误结果与日志；陌生错误被改为 `request_failed`。`tool_support.error_result` 仍把大多数此类失败安全地归为 `not_available`，因此不存在必须透传原始错误正文的理由。[客户端错误处理](../native_client.py)、[工具错误合同](../tool_support.py)

| 上游变化 | 与现有功能重叠 | 建议 |
| --- | --- | --- |
| `503 service_stopping` | 群修改、联系人修改、撤回 | 加入安全白名单。即使上游表明此次没有受理，也保留现有写入意图、原幂等键和回执核查，不另建一次提交。 |
| `503 session_superseded` / `push_session_superseded` | 联系人搜索、群成员读取、表情包列表与内容 | 白名单保留错误；如需重试，只对这些只读请求做有界重试。 |
| `409 media_voice_length_missing` / `media_server_id_missing` | 语音资产查询与下载 | 保留代码，继续映射为语音不可用，不把缺少身份信息的媒体交给 ASR。 |
| `502 sticker_pack_list_rejected` / `sticker_pack_captions_rejected` | 表情同步与表情包读取 | 保留代码；已支持的 `sticker_pack_detail_rejected`、`sticker_pack_item_not_found` 无需重复添加。 |
| `409 auth_required` | 未登录时表情发送/下载/同步；缓存命中的只读字节仍可用 | 保留代码，测试未登录时的降级结果，避免把它当成“表情不存在”。 |
| `400 invalid_sticker_id`，更严格的 preparation ID 校验 | 已保存表情查询、下载、表情制备 | 使用上游返回的 ID；本地不接受任意 ID 的现有边界保持。上游返回 ID 的正常请求不受影响。 |
| 大写 sticker ID 归一化后的 `409 idempotency_conflict` | 跨版本重复提交同一表情下载键的极端情况 | 升级期间不要规范化、改写已经持久化的请求或换新幂等键；收到冲突应核对原操作。 |

依据：[beta 错误到 HTTP status 的映射](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/packages/native-client-rust/crates/wechat-api/src/error_map.rs)、[错误合同枚举](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/packages/native-client-rust/crates/wechat-api/src/error_map_recorded.rs)、[表情 ID 校验提交](https://github.com/thisnick/agent-wechat/commit/6301a4f)、[未登录表情错误修复](https://github.com/thisnick/agent-wechat/commit/ff52dee)。

`authorization_generation_changed`、`completed_upload_retry_not_admitted`、`read_notification_boundary_unavailable` 和 `profile_format_key_required` 对应完成上传重试、标记已读、官方 profile 发现等接口，当前插件没有相关调用，无需为升级扩展功能。新增 `chat_history_item_required` 只会影响把合并记录当作普通消息查询媒体的客户端；我们目前没有这样处理合并记录。[上游映射](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/packages/native-client-rust/crates/wechat-api/src/error_map.rs)、[本地调用面](../native_client.py)、[本地准入](../adapter.py)

## 可选能力：合并聊天记录与批量下载

插件已经支持“群内引用合并记录 + 真正 @机器人”读取转发正文；直接收到合并记录则保持静默。`adapter.py` 的引用附件读取会检查目标消息的 `body` 是否以 `[Chat History]` 开头并包含换行，beta 仍保留这个正文格式，但媒体占位符更具体。因此旧功能需要用 beta payload 回归，不能笼统认定我们完全不支持合并记录。新增结构化条目和条目媒体才是可选的新能力。[本地使用说明](../README.md)、[引用合并记录入口](../adapter.py)、[beta 正文生成](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/packages/native-client-rust/crates/wechat-core/src/forwarded.rs)

`NativeMessage.chatHistory` 为 `49/19` 和已展开的 `49/40` 提供结构化条目，包含来源展示信息、正文、文件/链接信息以及嵌套记录。ID 是消息内部的位置，例如 `3_0`；不能当作独立 Native message ID 或本会话真实发言者身份。实现中已有总条目数、嵌套深度、文本/XML 限制和 `truncated` 标记。若未来接入，应将这些内容作为发送者提供的转发材料，沿用外层消息的当前会话、权限、撤回及体积边界。[chatHistory 数据结构与限制](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/packages/native-client-rust/crates/wechat-core/src/chat_history.rs)

即使暂不支持读取合并记录，也需处理大响应：beta 在通用消息归一化过程中追加 `chatHistory`，历史查询同样可能带回这些字段；当前客户端在分类前读取 JSON，并有 1 MiB 上限。本地通过实际 `NativeClient.messages` 验证：5 条记录仅带各 63 KiB 的 `body` 时为 323,063 字节，读取成功；各追加 4 个 60 KiB 的条目文本后为 1,552,908 字节，报 502 `request_failed`；富结构的 3 条分页为 931,758 字节，成功。每条 240 KiB 的条目文本未超过上游 256 KiB 文本预算。这是本地 mock 复现，尚无真实上游账号复现。[上游归一化](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/packages/native-client-rust/crates/wechat-core/src/profile.rs)、[条目限制](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/packages/native-client-rust/crates/wechat-core/src/chat_history.rs)、[客户端 JSON 限制](../native_client.py)

因此，忽略未知字段不足以保证历史读取兼容。应在 `native_client.py` 的现有 owner 内设计有界读取或分页策略，保留资源限制和游标安全，并用上游 fixture 确认单消息最坏上界。单个超大消息 GET 是否会阻塞 SSE 游标推进需要单独测试，不能从这次分页 mock 推断为已发生。[历史工具入口](../history_tools.py)、[事件读取入口](../adapter.py)

条目媒体使用 `GET /messages/{id}/items/{itemId}/media` 和 `POST /messages/{id}/items/{itemId}/media-transfers`；`MediaAsset` 增加可选 `itemId`，条目媒体留在 Daemon 私有文件中，不写回官方 profile。可先支持有界的转发文本，再单独设计条目媒体，避免把整段历史自动下载或混入当前群摘要。[条目媒体路由](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/packages/native-client-rust/crates/wechat-api/src/media.rs)、[条目媒体实现](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/packages/native-client-rust/crates/wechat-core/src/media_chat_history.rs)、[本地摘要入口](../summary.py)

`/downloads/preview`、`/downloads`、`/downloads/{id}`、`/downloads/{id}/content` 提供批量下载，能力通过 `capabilities.messageDownload` 宣告，任务为临时状态。单文件可流式返回，多项可打包 ZIP。它服务于导出需求，与现有图片、语音、PDF读取不是同一集成任务，不应作为本次兼容补丁的依赖。[下载路由](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/packages/native-client-rust/crates/wechat-api/src/downloads.rs)、[下载数据结构](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/packages/native-client-rust/crates/wechat-core/src/downloads/types.rs)

## 无需跟随修改的上游变化

| 变化 | 判断依据 |
| --- | --- |
| Rust 阻塞 API、OpenSSL 后端及未使用函数删除 | 我们是 Python HTTP/SSE 客户端，没有链接这些 Rust crate；不会因此要求改为 Rust 或迁移 Python HTTP 库。[删除提交](https://github.com/thisnick/agent-wechat/commit/0851ba3)、[本地传输模块](../native_client.py) |
| 通话等待、超时、结束状态修复 | 当前没有通话控制和音视频协议客户端，不在此次消费者接口面内。[通话修复](https://github.com/thisnick/agent-wechat/commit/75b52d4)、[本地客户端](../native_client.py) |
| 图片并发上传与授权 fence | `needs_review` 已被本地媒体发送处理为终态，保留验证即可；不要添加新的自动重发路径。[上游发送实现](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/packages/native-client-rust/crates/wechat-core/src/media_send.rs)、[本地发送处理](../native_client.py) |
| 大文件发送从整文件读回改为首段校验 | 本插件暂不支持普通文件发送，也不依赖 `verifiedSha256`/`uploadReadbackScope` 结果字段。[上游读回实现](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/packages/native-client-rust/crates/wechat-core/src/media_readback.rs)、[本地功能说明](../README.md) |
| Daemon 数据库读写优化、heldBatches 诊断、XML Writer 重构 | 由 Daemon 负责；插件无需解析上游内部数据库或重新实现 XML。外部状态库编辑仍不受支持。[数据库优化提交](https://github.com/thisnick/agent-wechat/commit/345db4a)、[heldBatches 提交](https://github.com/thisnick/agent-wechat/commit/6299b35)、[XML 修复](https://github.com/thisnick/agent-wechat/commit/e7c74cf) |
| Desktop UI 与 `wx` CLI 改动 | 插件通过 `/v1` 集成，没有嵌入 Desktop 或调用 CLI。[本地架构说明](architecture.md) |

## 接口与部署核查记录

逐项比较上游 checked-in snapshots：`v3.9.0` 与 `v3.10.0` 的 `openapi.json`、`routes.txt` 完全相同；beta 删除 9 个 method/path 组合，增加 7 个（批量下载 5 个、条目媒体 2 个）。共同路由中只有顶层消息媒体查询的说明更新；既有 schema 的变化为新增 `NativeMessage.chatHistory` 和 `MediaAsset.itemId`。没有发现其余现有消息、SSE、发送、Job、Operation、账号状态结构的破坏性差异。这是静态契约比较，不证明运行时语义完全不变。[v3.9.0 OpenAPI](https://github.com/thisnick/agent-wechat/blob/v3.9.0/interfaces/http/openapi.json)、[v3.10.0 OpenAPI](https://github.com/thisnick/agent-wechat/blob/v3.10.0/interfaces/http/openapi.json)、[beta OpenAPI](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/interfaces/http/openapi.json)

三者的 `interfaces/storage/account.txt`、`registry.txt`、`deploy/native/compose.yaml` 和 `Dockerfile` 完全相同，没有发现这次升级要求修改挂载、端口或原生状态库存储接口。运行中的实例仍应保留原卷、账号、server/instance 身份和插件游标；不能通过清空状态库来绕过升级错误。[beta 存储接口](https://github.com/thisnick/agent-wechat/tree/v4.0.0-beta.0/interfaces/storage)、[beta 部署目录](https://github.com/thisnick/agent-wechat/tree/v4.0.0-beta.0/deploy/native)、[本地状态隔离实现](../state.py)

核查时 GHCR 的 `v3.9.0`、`v3.10.0` 和 `v4.0.0-beta.0` 镜像 manifest 均返回 200。beta 是包含 `linux/amd64` 与 `linux/arm64` 的 OCI index，digest 为 `sha256:a31524200f72cd8bbe4f60cc8e2b2bd70adcac06e275201bbfdd6cd786821023`；这只证明发布产物可获取，没有验证镜像启动或真实账号工作。发布版本的 npm 与部署发布是独立步骤，不应由 GitHub release 名称推断 npm 已同步。[上游镜像部署声明](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/deploy/native/compose.yaml)、[发布流程说明](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.0/RELEASING.md)

## 后续补丁的最小验证范围

1. `tests/test_connection_recovery.py`：创建/轮询/二维码只注册正式路由；保留错误账号、Operation 身份、QR 代际、权限和刷新测试，并覆盖 404 旧路由不可用。无需建立版本探测回退。
2. `tests/test_native_client.py`、`tests/test_history_tools.py` 及相关语音/表情测试：合法长历史分页保持可用，体积限制不被移除；新增错误码仍只输出安全代码，HTTP status 保留；鉴权失败、只读临时失败保持可控降级。
3. 现有图片发送测试：CDN 过程中授权改变后的 `needs_review` 不会变为成功或新提交，保留原 Job、幂等键。
4. `tests/test_quotes.py`：使用 beta 合并记录正文及大记录 payload，确认引用读取、`[Chat History]` 前缀、真 @、撤回和长度限制。
5. 对实际修改的 Python 文件跑 Ruff；有面板行为改动时再跑 `tests/test_connection_ui.py`。
6. 独立测试账号验收面板扫码登录、SSE 重连、文本/引用/@、图片/原生语音/视频、表情、联系人与名片；确认 Native 接受与微信最终送达分别核对。

本次交付仅新增研究文档，已检查引用文件路径与文档 diff。额外使用项目 `.venv` 和原始 `NativeClient` 对本地 aiohttp mock 验证：仅开放 beta 正式登录路由时，现有三个旧路由请求均返回 404；正式创建/轮询/二维码接口分别返回 202/200/200。`service_stopping`、`session_superseded`、`media_voice_length_missing`、`auth_required` 的 mock 响应均保留 HTTP status，但被现有白名单改为 `request_failed`。现有 `tests/test_connection_recovery.py` 为 58 passed，但其中仍断言旧路径，因此不能据此声称 beta 登录兼容；现有 `tests/test_quotes.py` 为 80 passed，同样未替代 beta Daemon 验收。未修改应用代码，未运行 beta Daemon，未执行真实账号验收。
