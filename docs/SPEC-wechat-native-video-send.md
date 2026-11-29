# 微信原生视频发送方案（#26）

让 AstrBot 插件通过 `Video` 消息组件在私聊和群聊中发送可直接播放的微信原生视频。支持 `event.send()`、普通回复和 `send_by_session()` 主动发送。首版交付发送能力，接收和转发收到的视频留作独立任务。[Issue #26](https://github.com/neozhu/astrbot-plugin-wechat-native/issues/26)

## 已核对的 Native 接口

以实际部署的 agent-wechat **v3.3.0 daemon** 为验收目标。v2.9.0 源码已经定义 `kind=video` 和 `videoQuality`，因此插件按账号能力判断能否发送。旧版本的实际行为另行验证。[v3.3.0 发布说明](https://github.com/thisnick/agent-wechat/releases/tag/v3.3.0) · [v2.9.0 请求类型](https://github.com/thisnick/agent-wechat/blob/v2.9.0/packages/native-client-rust/crates/wechat-core/src/media_types.rs#L68-L126)

1. `GET /v1/accounts/{account}/capabilities` 检查 `mediaKinds` 包含 `video`，并读取 `mediaUploadMaxBytes` 和 `mediaSendMaxBytes.video`。能力读取需要 `read`，上传、提交和发送作业查询需要 `send`，沿用现有机器人 Token。[能力响应](https://github.com/thisnick/agent-wechat/blob/v3.3.0/packages/native-client-rust/crates/wechat-api/src/actions.rs#L145-L170) · [路由权限](https://github.com/thisnick/agent-wechat/blob/v3.3.0/packages/native-client-rust/crates/wechat-api/src/http_route_table.rs)
2. `POST /v1/accounts/{account}/uploads` 用 multipart 的 `file` 字段上传视频字节，验证响应中的 `id`、`byteLength` 和 `sha256`。[附件上传接口](https://github.com/thisnick/agent-wechat/blob/v3.3.0/docs/src/content/docs/use/media.mdx#http-api-and-sdk) · [上传校验](../native_client.py#L2217)
3. `POST /v1/accounts/{account}/sends` 带 `Idempotency-Key`，提交 `{"threadId":"目标会话","kind":"video","sourceId":"上传返回的 id"}`。省略 `videoQuality` 时默认为 `normal`。daemon 负责测时长、转码和生成缩略图，首版直接使用这一行为。[发送处理](https://github.com/thisnick/agent-wechat/blob/v3.3.0/packages/native-client-rust/crates/wechat-api/src/media.rs#L621-L672) · [视频画质和请求类型](https://github.com/thisnick/agent-wechat/blob/v3.3.0/docs/src/content/docs/use/quality.mdx#http-api-and-sdk)
4. HTTP `202` 返回作业。先记录作业 ID，再查询 `GET /v1/accounts/{account}/jobs/{id}`。提交结果丢失时，按原键查 `GET /v1/accounts/{account}/sends/by-idempotency-key`。作业可能先记录 `accepted`，之后才写入 `result.messageIds`。Native 的 `accepted` 表示微信已接受，收件端能否播放需单独验收。[发送恢复](https://github.com/thisnick/agent-wechat/blob/v3.3.0/docs/src/content/docs/how-it-works/sends.mdx) · [回执持久化](https://github.com/thisnick/agent-wechat/blob/v3.3.0/packages/native-client-rust/crates/wechat-core/src/media.rs#L4527-L4536) · [本地消息投影](https://github.com/thisnick/agent-wechat/blob/v3.3.0/packages/native-client-rust/crates/wechat-core/src/media.rs#L4826-L4839)

## 实现步骤

| 文件 | 变更 |
| --- | --- |
| [event.py](../event.py#L225) | 从 AstrBot 导入 `Video`，让 `serialize_chain()` 像处理 `Image` 和 `Record` 一样保留视频的位置。纯视频产生一个视频分段。`Plain → Video → Plain` 保持顺序，显式引用及群 `@` 由首段非空文本承载。使用 AstrBot 分段回复时，把带引用或 `@` 的文字放在视频前。 |
| [native_client.py](../native_client.py#L563) | 增加视频源解析，按 `file → url → path` 查找，接受本地路径、`file:` URI、公开 HTTP(S)、`base64://` 和 `data:video/...;base64`。复用现有有界读取和公开地址校验，沿用对 DNS、重定向、端口及代理的限制。基于内容识别允许的 MP4/MOV 容器并确定 MIME，由 Native 的 FFprobe 验证视频流和编解码器。使用固定的安全上传文件名，业务日志只记录脱敏错误。 |
| [native_client.py](../native_client.py#L2168) | 加 `send_video()`，复用 `_upload_source()`、`_submit_send()` 和 `_send_media()`。视频分段开始时查询当前账号能力，缺少视频能力或合法大小字段时停止于上传前。将 `_send_media()` 的单消息成功校验扩展到视频，保留语音分段规则。 |
| [adapter.py](../adapter.py#L1194) | 在现有循环门控、发送锁和 `track_send_task` 内分派视频。写入 `begin_send()` 后才上传，上传后、提交前重新核对源消息、引用及撤回状态。沿用 `record_send_id()`、`finish_send()` 和现有消息状态转换，视频每段一个作业，复用当前 `sends` 表。 |
| [config.py](../config.py) · [README.md](../README.md) · [docs/features.md](features.md) | 增加首版视频内部大小和等待常量。说明调用方式、来源、大小、daemon 依赖和回执排障。 |

固定的 AstrBot SDK 提供 `Video.fromFileSystem()`、`Video.fromURL()` 和 `Video.fromBase64()`。这些构造函数填写纯视频回复所需的 `Video.file`。插件直接读取源字段，避免由 SDK 的通用下载路径接管公开 URL 的网络规则。[AstrBot `Video` 源码](https://github.com/AstrBotDevs/AstrBot/blob/f61a7f42696da6df25dc7a249ec9b8d54ed9da18/astrbot/core/message/components.py#L267-L330) · [AstrBot 回复阶段](https://github.com/AstrBotDevs/AstrBot/blob/f61a7f42696da6df25dc7a249ec9b8d54ed9da18/astrbot/core/pipeline/respond/stage.py)

```python
from astrbot.api.event import MessageChain
from astrbot.api.message_components import Plain, Video

await event.send(MessageChain([
    Plain("这是生成的短片。"),
    Video.fromFileSystem("/path/to/clip.mp4"),
]))
```

### 大小和等待

- 首版采用 **25 MiB 视频源文件上限**，实际取它与 daemon 上传上限、视频发送上限的最小值。沿用当前逐段有界缓冲，按实际读取字节检查本地文件、HTTP 响应和 base64，覆盖缺少 `Content-Length` 的情况。Native v3.3.0 的 512 MiB 是源文件上限，且播放副本另有约 25 MiB 限制。若将来需要大文件，先让插件以流式读写和计算哈希，再调高上限。[源文件上限](https://github.com/thisnick/agent-wechat/blob/v3.3.0/docs/src/content/docs/use/media.mdx) · [播放限制](https://github.com/thisnick/agent-wechat/blob/v3.3.0/docs/src/content/docs/use/quality.mdx)
- 视频独立使用有界超时，公开 URL 下载和 Native 上传各 60 秒，提交后的作业查询 360 秒。Native 单次视频准备可达 300 秒。当前适配器在消息链完成前持有发送锁，因此视频等待期间同一实例的其他发送也会排队。超时后结束本次链并保留原键和已知作业 ID，daemon 仍可能完成作业。[发送锁](../adapter.py#L1237) · [daemon 视频准备](https://github.com/thisnick/agent-wechat/blob/v3.3.0/packages/native-client-rust/crates/wechat-core/src/media_video.rs#L13-L40) · [作业等待](https://github.com/thisnick/agent-wechat/blob/v3.3.0/docs/src/content/docs/use/media.mdx)
- FFmpeg 和 FFprobe 部署在 daemon 所在环境。官方 Native Dockerfile 已安装 FFmpeg，二进制部署可用 `wx daemon doctor` 检查。[Native Dockerfile](https://github.com/thisnick/agent-wechat/blob/v3.3.0/deploy/native/Dockerfile#L33-L37) · [v3.3.0 发布说明](https://github.com/thisnick/agent-wechat/releases/tag/v3.3.0)

### 回执判定

核对作业的 `id`、`accountId`、`threadId`、`kind=send` 和 `sourceId`。收到 `accepted` 且有稳定的非空字符串 `serverMessageId` 和恰好一个非空字符串 `result.messageIds` 元素时，才记视频分段成功。投影仍待确认时继续查询原作业。身份不匹配、超时或明确标记 `needs_review` 时保留待核查状态。链中已有成功分段且后续失败或未知时保留 `partial`，停止发送余下分段。整个流程没有自动重发，也没有文件或链接卡片回退。[媒体回执处理](../native_client.py#L2312) · [消息状态转换](../state.py#L578) · [Native 恢复语义](https://github.com/thisnick/agent-wechat/blob/v3.3.0/docs/src/content/docs/how-it-works/sends.mdx)

## 验收

1. 新增 `tests/test_send_video.py`，使用项目固定的 AstrBot SDK 和现有 `serve` fixture。覆盖私聊回复、群聊回复和主动发送，验证混合消息顺序、multipart 字节、`kind=video` 请求以及单作业回执。至少一例覆盖 `accepted` 先于 `messageIds` 的时序。
2. 覆盖超限和伪装格式、无视频能力、不安全 URL 或重定向、上传后源消息和引用被撤回、提交响应丢失时只查原键、回执身份不符、等待超时、部分成功及停机取消。验证失败后停止余下分段，未知结果保留原 key 和已知 job ID。
3. 运行视频测试及现有图片、语音、出站和回执回归。

   ```powershell
   python -m ruff check event.py adapter.py native_client.py config.py tests/test_send_video.py
   python -m pytest tests/test_send_video.py tests/test_send_images.py tests/test_voice.py tests/test_adapter.py tests/test_config_state.py tests/test_native_client.py tests/test_quotes.py tests/test_loop_guard.py -q
   ```

4. 用已升级的 v3.3.0 在测试私聊和测试群各发一个短 MP4。在另一台微信客户端确认它显示为原生视频、可播放并正常显示缩略图。再发一次文字加视频的消息链核对顺序，同时检查 daemon 作业和插件发送记录。真实账号验收尚未执行。
