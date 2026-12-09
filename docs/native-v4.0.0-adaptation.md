# Native v4.0.0 适配记录

适配始于 2026-12-06，正式版源码复查于 2026-12-07 完成。上游于北京时间 2026-12-07 02:40 发布 v4.0.0。下表记录适配和复查对应的标签与提交。 [正式版发布记录](https://api.github.com/repos/thisnick/agent-wechat/releases/tags/v4.0.0) · [beta.0 调研记录](research-native-v4.0.0-beta.0.md)

| 上游版本 | Commit |
| --- | --- |
| [v4.0.0-beta.0](https://github.com/thisnick/agent-wechat/releases/tag/v4.0.0-beta.0) | `f07f7bbf18b33d79c443c0c95f73d0735c102a40` |
| [v4.0.0-beta.1](https://github.com/thisnick/agent-wechat/tree/v4.0.0-beta.1) | `129a746d2ab5b7d1fff3f85c683d92a232da2ba9` |
| [v4.0.0-beta.2](https://github.com/thisnick/agent-wechat/releases/tag/v4.0.0-beta.2) | `6fb433af642fb6e87afd03f64bdfb1c2109dd52f` |
| [v4.0.0](https://github.com/thisnick/agent-wechat/releases/tag/v4.0.0) | `90baeb1002cf9ec213f9c27367e248b13fab45de` |

## beta.0 已完成的适配

| 范围 | 当前行为 | 回归测试 |
| --- | --- | --- |
| 面板登录 | 创建登录使用 `POST /auth/login`。查询状态和二维码使用 `GET /operations/{id}` 和 `GET /operations/{id}/qr?generation=N`。请求使用管理凭据，并校验账号、操作标识和二维码代次。 | [连接恢复](../tests/test_connection_recovery.py) |
| 消息与历史响应 | 单条消息的 JSON 上限为 **2 MiB**，当前会话历史和搜索页为 **33 MiB**，通用 JSON 上限为 **1 MiB**。扩大消息响应上限后，带长 `chatHistory` 的消息可以推进 SSE 游标。搜索保留 Native 的分页游标，引用正文最多交给模型 16,384 字符。 | [客户端](../tests/test_native_client.py) · [历史工具](../tests/test_history_tools.py) · [引用](../tests/test_quotes.py) |
| 安全错误码 | 客户端保留 HTTP 状态，并放行已知的停机、会话切换、语音元数据缺失、表情包读取失败、鉴权和幂等冲突错误码。 | [错误码白名单](../native_client.py) · [客户端测试](../tests/test_native_client.py) · [语音](../tests/test_voice.py) · [表情同步](../tests/test_sticker_commands.py) |
| 不确定的写操作 | 图片发送遇到授权变化时保留原作业和 `needs_review`。群修改遇到 `service_stopping` 后按原幂等键核对。 | [图片发送](../tests/test_send_images.py) · [微信操作](../tests/test_wechat_actions.py) |

## beta.1 已完成的适配

| 范围 | 当前行为 | 回归测试 |
| --- | --- | --- |
| 登录与作业查询 | 插件继续使用 `/operations` 和 `/jobs`。beta.1 将它们保留为 `/account-operations` 和 `/media-jobs` 的兼容路径。 [上游路由变更](https://github.com/thisnick/agent-wechat/pull/1009) | [连接恢复](../tests/test_connection_recovery.py) · [客户端](../tests/test_native_client.py) |
| 文件上传完成 | 上传通知 `49/74` 和 `49/131` 保持静默。`message.updated` 的 `file_upload_completed` 让已完成的 `49/6` 文件进入现有 PDF 流程。同一条消息只交付一次。升级前已记入日志的上传通知保留原身份，完成事件推进游标。回放时，单条消息查询返回 `404 media_not_cached` 后推进游标。 [上游文件合并行为](https://github.com/thisnick/agent-wechat/pull/994) | [PDF](../tests/test_pdf.py) |
| 拍一拍 | 已启用的群里拍中机器人可以直接唤醒，私聊沿用会话权限。群聊事件使用 Native 结构化摘要的 `fromId` 识别发起人。拍向其他群成员的记录保持静默，撤回会拦截回复。用户也可明确请求机器人拍当前会话内已核实的成员。 [上游拍一拍协议](https://github.com/thisnick/agent-wechat/pull/1000) | [拍一拍](../tests/test_pats.py) |
| 群接龙 | 群成员真正 @ 机器人后可以发起原生接龙，或引用接龙统计。统计按同一接龙的 `noteId` 选最新的本地版本。查找范围为近期四页，每页最多 50 条消息。每份接龙最多读取 200 个原生条目，发起时附带的机器人填写提示排除在统计外。群友续接保持静默。 [上游接龙读取](https://github.com/thisnick/agent-wechat/pull/996) · [上游接龙发送](https://github.com/thisnick/agent-wechat/pull/997) | [群接龙](../tests/test_group_notes.py) |
| 合并转发内的图片和 PDF | 在群里引用转发记录并真正 @ 机器人后，按序号或 PDF 文件名读取一个明确的条目。插件用 `chatHistory` 中条目的 `id` 请求 `GET /messages/{id}/items/{itemId}/media`，需要下载时请求 `POST /messages/{id}/items/{itemId}/media-transfers`。附件校验账号、消息和条目身份。大小上限为 **10 MiB 图片**和 **20 MiB PDF**。读取中撤回原记录或条目身份变化时停止交付。 [上游 beta.1 接口](https://github.com/thisnick/agent-wechat/blob/v4.0.0-beta.1/interfaces/http/routes.txt) | [转发附件](../tests/test_forwarded_media.py) · [引用](../tests/test_quotes.py) |

路由表中的账号内路径以 `/v1/accounts/{account}` 为前缀。用户操作示例见 [消息引用](features.md#消息引用回复)、[拍一拍](features.md#微信拍一拍)和[群接龙](features.md#微信群接龙)。

## 正式版源码复查

`v4.0.0-beta.1`、`v4.0.0-beta.2` 与 `v4.0.0` 的 HTTP 路由表和 OpenAPI 文件逐字节一致。beta.1 之后的 8 个提交涉及发布版本、客户端界面、测试和模拟器。正式版发布说明汇总了 beta 阶段的接口变更。按已核对的接口，插件可以沿用现有 beta 适配。 [标签对比](https://github.com/thisnick/agent-wechat/compare/v4.0.0-beta.1...v4.0.0) · [路由表](https://github.com/thisnick/agent-wechat/blob/v4.0.0/interfaces/http/routes.txt) · [OpenAPI](https://github.com/thisnick/agent-wechat/blob/v4.0.0/interfaces/http/openapi.json) · [CLI 变更日志](https://github.com/thisnick/agent-wechat/blob/v4.0.0/packages/cli/CHANGELOG.md#400)

- **登录与作业**。`POST /auth/login` 继续创建登录操作。`/operations/{id}`、其二维码查询和 `/jobs/{id}` 继续作为兼容路径，二维码查询仍支持 `generation`。发布说明列出的 `/login-attempts`、`/event-log` 和 `/access-tokens` 已在 beta.0 阶段移除。 [正式版发布说明](https://github.com/thisnick/agent-wechat/releases/tag/v4.0.0) · [路由表](https://github.com/thisnick/agent-wechat/blob/v4.0.0/interfaces/http/routes.txt) · [beta.0 路由对照](research-native-v4.0.0-beta.0.md)
- **文件更新**。上传完成保留同一个 `messageId`，发出 `message.updated`，其 `data.change` 为 `file_upload_completed`。文件已保存或先被撤回时，通知被移除，变更值为 `file_upload_removed`。 [事件实现](https://github.com/thisnick/agent-wechat/blob/v4.0.0/packages/native-client-rust/crates/wechat-core/src/message_commit.rs#L7-L26) · [完成事件测试](https://github.com/thisnick/agent-wechat/blob/v4.0.0/packages/native-client-rust/crates/wechat-core/src/sync_upload_notices_tests.rs#L159-L169) · [移除事件测试](https://github.com/thisnick/agent-wechat/blob/v4.0.0/packages/native-client-rust/crates/wechat-core/src/sync_upload_notices_tests.rs#L267-L274)
- **回执与条目媒体**。`POST /sends` 继续要求 `Idempotency-Key`，可用 `/sends/by-idempotency-key` 查询原回执。`accepted` 表示微信已受理，实际送达由接收端验收。条目媒体查询和下载作业仍使用转发条目的 `id`，附件元数据通过 `itemId` 标识所属条目。 [回执与条目媒体路由](https://github.com/thisnick/agent-wechat/blob/v4.0.0/interfaces/http/routes.txt#L1861-L1869) · [发送与下载路由](https://github.com/thisnick/agent-wechat/blob/v4.0.0/interfaces/http/routes.txt#L1920-L1928) · [附件字段与作业状态](https://github.com/thisnick/agent-wechat/blob/v4.0.0/interfaces/http/routes.txt#L380-L412) · [文本发送状态](https://github.com/thisnick/agent-wechat/blob/v4.0.0/interfaces/http/routes.txt#L1269)
- **状态与续读**。v3.9.0、beta.1 和正式版的账号及注册库结构清单、Native Compose 示例逐字节一致。升级验收时保留 Native 数据卷和插件状态，核对 `/v1/status.serverId` 及 SSE 游标续读。 [账号库](https://github.com/thisnick/agent-wechat/blob/v4.0.0/interfaces/storage/account.txt) · [注册库](https://github.com/thisnick/agent-wechat/blob/v4.0.0/interfaces/storage/registry.txt) · [Native Compose](https://github.com/thisnick/agent-wechat/blob/v4.0.0/deploy/native/compose.yaml) · [插件的续读规则](operations.md)

GHCR 发布的 `ghcr.io/thisnick/agent-wechat-native:v4.0.0` 多架构镜像索引摘要为 `sha256:835392382fc4cf7be68ffadc8c18a66777d27aa992556511accc3b661a461c7b`。`linux/amd64` 和 `linux/arm64` 的镜像配置均标明版本 `4.0.0` 和表中的正式版提交。部署环境实际使用的镜像摘要待验收时记录。 [GHCR 镜像](https://github.com/thisnick/agent-wechat/pkgs/container/agent-wechat-native?tag=v4.0.0)

## beta 适配验证

beta.1 适配完成时，全量测试 **1215 项通过**，使用模拟 Native HTTP 和 SSE，包含 Chromium 面板测试。Ruff、模块编译和 `git diff --check` 均通过。正式版已完成源码和接口复查，实际守护进程与真实微信账号验收待执行。

在项目 Python 环境中复跑全量检查。依赖和 Chromium 的安装命令见 [测试工作流](../.github/workflows/tests.yml)。

```powershell
python -m ruff check .
python -m pytest --cov=. --cov-report=term-missing
python -m compileall -q adapter.py event.py native_client.py main.py wechat_actions.py forwarded_media.py group_note_tools.py
```

## 正式版部署验收清单

1. 记录实际部署的镜像摘要，与上方 GHCR 发布记录核对。
2. 复跑自动化检查。使用隔离的测试账号和状态卷验证正式版升级，确认重连后保留原账号、服务端身份和 SSE 游标，旧游标可续读，撤回墓碑继续生效。
3. 实测面板创建登录、状态轮询、二维码刷新和扫码成功。覆盖普通凭据与管理凭据的权限边界。
4. 实测文本、群内真实 @ 和引用。发送图片、语音、视频及表情。用测试账号核对原作业的回执和客户端收到的消息。另跑一次图片发送中途失去授权的场景，核对原作业保留和重复提交次数。
5. 由微信客户端发一份 PDF。确认上传通知保持静默，完成后的同一条消息可读取。覆盖离线回放、完成前撤回、完成后撤回和旧通知记录跨版本的场景。
6. 在私聊和群里拍机器人，核对是否按当前会话设置唤醒。再拍其他群成员、撤回一条已唤醒的拍一拍，并用同名目标验证主动发送的消歧。
7. 发起两条群接龙，由不同成员续接。引用早期副本查询人数，核对最新条目、发起提示、人数不明和同名接龙的处理。
8. 引用一条带嵌套图片及 PDF 的合并转发，分别核对按序号和文件名选择、缓存命中、下载回执、大小限制以及撤回中止。通过群里只问正文的场景确认附件接口的调用次数为零。
9. 保存验收结论和证据。通过后更新 README 和部署示例的推荐 Native 版本。

| 验收记录 | 状态 |
| --- | --- |
| 正式标签、Commit、发布镜像摘要 | 已核对，见上文 |
| 源码、接口和存储清单对照 | 已完成，见正式版源码复查 |
| 实际部署镜像摘要、测试日期、AstrBot 版本、部署环境 | 待记录 |
| 自动化复跑、守护进程实测、真实账号验收 | 待执行 |
| 实测结果、遗留问题、证据位置 | 待记录 |
