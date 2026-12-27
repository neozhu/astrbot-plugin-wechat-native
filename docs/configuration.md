# WeChat Native 机器人配置

[返回 README](../README.md) · [同机 Docker 部署](deployment.md) · [功能使用指南](features.md)

填写连接信息前，先启动 agent-wechat-native 并登录微信。全新环境推荐使用 Native `v4.18.0`。
安装插件后，为机器人选择 AstrBot 配置文件，并在该配置中选择模型。

使用[联系人标签与拼音搜索](features.md#联系人标签与拼音搜索native-v410)或[新增群搜索与设置](features.md#群搜索与群设置native-v410)，需要 Native `v4.1.0` 或更新版本。

![WeChat Native 机器人参数配置](wechat-nactive.png)

## 连接信息

在 AstrBot 中打开 **机器人 → 新增机器人 → WeChat Native**，填写以下连接信息。

| 字段 | 填写说明 | 同机 Docker 示例 |
| --- | --- | --- |
| `server_url` | AstrBot 能访问的 Native 地址，可带 `/v1` | `http://127.0.0.1:6174` |
| `account_id` | Native 的账号 `id`，从 `wx accounts list` 获取；不是微信号 | 替换为实际 ID |
| `token_file` | Token 文件的**容器内路径**，优先于 `token` | `/run/secrets/wechat-api-token` |
| `token` | 不用文件时先清空 `token_file`，再填写 Native API Token，会保存在 AstrBot 配置里 | 使用文件时留空 |
| `ca_cert` | HTTP 忽略此项。HTTPS 留空使用系统默认 CA，填写后仅信任指定的 CA。可粘贴完整 PEM 证书（支持多张证书），或填写证书文件的**容器内路径**。仅影响 Native 连接（含管理操作、连接检测、面板登录），不影响公网媒体下载。更换证书后重启机器人 | 留空 |

跨主机部署或从 HTTP 切换到 HTTPS 前，请先阅读[证书生成、挂载与切换注意事项](deployment.md#https-与私有-ca-部署)。

Native Token 需要目标账号的 **read + send + media** 权限。同机 Docker 示例让两个容器读取同一份 Token 文件。
模型 API Key 在 AstrBot 的模型设置中配置；更换 Token 文件后重启机器人。
机器人首次绑定时从当时的最新事件之后开始接收，需要 Native `v2.9.0` 或更高版本。已有状态库会从保存的游标续读。

## 回复规则

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `enable_private_reply` | `true` | 是否回复私聊 |
| `enable_location` | `false` | 启用静态位置卡片收发。地点和坐标可能进入模型上下文，需 Native v4.15.0+ |
| `voice_transcription_provider` | `astrbot` | 可选 `wechat` 或 `wechat_fallback`，需要媒体权限，详见[语音识别方式](features.md#静态位置与语音转写native-v4150) |
| `enable_media` | `true` | 启用图片、PDF 与语音接收；群聊支持引用媒体 + @提问，或先发送再 @并使用读取指令 |
| `receive_albums` | `true` | 开启 `enable_media` 后合并微信原生相册和私聊连续图片，每批最多 9 张。见[微信相册收发](features.md#微信相册收发) |
| `send_albums` | `true` | Native v4.8.0 起批量发送同一消息链中连续的图片和视频，至少 3 项时请求合并展示 |
| `image_quality_original` | `false` | 以原图画质发送图片；关闭时按标准画质发送，微信端会压缩。开启后 JPEG 原样发送，PNG、GIF、WebP 转为全分辨率 JPEG |
| `video_max_mb` | `25` | 单个发送视频源文件的大小上限，填写正整数，单位 MB（1 MB = 1,048,576 字节）。实际取此值和 Native 上传、视频发送上限中的最小值 |
| `send_gif_as_sticker` | `true` | GIF 以微信表情发送；开启时走 Native 的贴纸制备通道，失败则回退普通图片 |
| `gif_sticker_compression` | `auto` | 超出表情通道限制的 GIF 如何压缩：`auto` 按源图参数直接选档，缩小画面、抽帧与减色；`conservative` 只缩小和减色、不抽帧；`none` 不压缩 |
| `enable_stickers` | `false` | 开启原生表情读取、查找与发送及管理员私聊 `/表情包同步` 指令；视觉读取还需 `enable_media` |
| `allowed_users` | `[]` | 私聊 senderId 白名单，空列表允许所有普通私聊，不限制群成员。插件始终忽略 ClawBot（`@weclaw`）消息，也不会向该类会话发送消息 |
| `group_reply_mode` | `mention` | `mention` 要求真正 @ 机器人，或未 @ 他人时直接引用机器人消息。`all` 会交付支持的群消息并唤醒。`probability` 显示为「由 AstrBot 判断是否回复」，支持真实 @、未 @ 他人时直接引用机器人消息，以及群会话生效的唤醒词与主动回复设置。`disabled` 关闭群聊 |
| `group_reply_style` | `mention` | 群聊回复方式：`mention` @触发者；`quote` 引用触发消息；`plain` 直接发送 |
| `enable_group_red_packet_reply` | `false` | 群红包自动暖场。在允许回复的群里，无需 @，同群 30 秒内最多回复一次 |
| `allowed_groups` | `[]` | 群 threadId 白名单，通常以 `@chatroom` 结尾；空列表允许所有群 |
| `unique_session` | `true` | 同群不同成员独立会话；关闭后同群共享会话 |

要在群里用唤醒词，将 **群聊触发模式** 设为 **由 AstrBot 判断是否回复**。
在该群会话使用的 AstrBot 配置文件中，进入 **平台与消息 → 基本 → 唤醒词** 并添加 `kafka`，
然后在群里发送 `kafka你好` 即可唤醒。无需 @ 机器人或启用主动回复。
如果该会话单独覆盖了唤醒词，以会话设置为准。 [AstrBot 会话配置映射](https://docs.astrbot.app/use/custom-rules.html)

用户 ID 和群 ID 可用 Native 的 `wx contacts find 名字`、`wx chats list` 查询。
开启 `enable_media` 后，`all` 和 `probability` 会交付群内直发图片、语音和支持的媒体引用。直发原生表情还需开启 `enable_stickers`，并有可读取的预览。
手打 `@名字` 或仅 @全体不会触发默认群回复。
在 **机器人 → WeChat Native → 群聊回复方式** 下拉框中，可选择 **@触发者 / 引用触发消息 / 直接发送**，默认保留 @触发者。
该设置只控制回复样式，不改变群聊的 @唤醒规则。分段回复仅首段自动 @或引用；纯图片/语音直接发送。
插件或 AstrBot 全局回复装饰已显式添加的 @、引用仍保留；若希望完全由此选项控制，请关闭 AstrBot 全局的“@回复”和“引用回复”。
自动 @所需的群成员资料刷新失败时，会省略该自动 @并继续回复正文；显式 @仍需资料可用。
AstrBot 的模型开关、全局白名单和插件权限仍需正确配置。

图片识别需保持 `enable_media: true`，并为机器人配置支持视觉（Vision）的模型。
如需私聊也默认引用原消息，可在 AstrBot 配置文件中开启 `platform_settings.reply_with_quote`；
引用范围与限制见[消息引用回复](features.md#消息引用回复)。

## 微信附件库

机器人表单提供两个开关，默认均关闭。

- **启用微信附件库**（`enable_attachments`）。开启后在面板「附件管理」中维护文件和授权。[查看使用示例](features.md#微信附件库)
- **自动生成附件标题和用途**（`attachment_auto_describe`）。默认关闭。开启后，私聊和群聊保存的微信图片会发送给 AstrBot 默认对话模型生成标题和用途，包括存入「待整理」等仅管理员可见目录的图片。面板上传和其他聊天附件仅在非私有目录自动生成草稿。面板生成草稿时会发送图片原件或其他文件的文件名和部分内容。

默认单附件上限 100 MiB，每个机器人共用 1 GiB 空间。原生视频归档使用附件上限，与发送视频的 `video_max_mb` 分开。微信图片仍限制为 10 MiB，微信语音归档限制为 25 MiB。已有自定义上限保持不变。同一群内重复发送同一附件需间隔 5 分钟。默认由模型判断用户是否明确索取，自动生成描述关闭。

新附件库默认使用插件数据目录，随 [AstrBot 数据](deployment.md)一起持久化。已有自定义设置仍按原值读取，详见[运行时参数](SPEC-wechat-attachments.md#8-配置项定义configpy)。

## 群聊摘要配置

在机器人参数中开启 `enable_group_summary`，保持 `group_reply_mode: mention`。
群内真正 @机器人发送 `总结群聊` 或 `群聊摘要` 即可触发。

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `enable_group_summary` | `false` | 开启后在内存缓存允许群的实时文本，供手动生成摘要 |
| `summary_max_messages` | `200` | 每群缓存条数，范围 1–500 |
| `summary_window_minutes` | `60` | 摘要时间范围，单位分钟，范围 1–1440 |

仅收集开启后收到的实时文本；缓存仅在内存中，重启即清空。
生成摘要会将选中的群聊记录发送给当前会话配置的模型。完整范围与限制见[群聊摘要](features.md#群聊摘要)。

## 当前聊天工具配置

先看[私聊和群聊工具推荐](features.md#私聊和群聊工具推荐)，按场景选择 AstrBot 人格可用的工具，再对照下表开启对应功能。

| 配置 | 默认值 | 用途 |
|---|---|---|
| `enable_history_tools` | `false` | 开启历史搜索、最近消息、群资料及成员查询。Native v4.1.0 起支持管理员私聊搜索群，v4.2.0 起可按请求读取公众号正文 |
| `profile_management_mode` | `disabled` | [管理员私聊管理资料](features.md#微信账号管理native-v4100)。`disabled` 关闭，`read` 仅查看，`edit` 查看和修改。面板权限独立 |
| `enable_wechat_actions` | `false` | 开启当前群管理、自身消息撤回和管理员私聊的收藏笔记。群设置和群邀请二维码需要 Native v4.1.0，[收藏笔记](features.md#微信收藏笔记native-v450)保存和取回需要 v4.5.0，搜索需要 v4.17.0 |
| `moments_cron_job_ids` | `[]` | 授权自动公开发布朋友圈的 AstrBot 未来任务 ID，投递地须为当前机器人的管理员私聊。[配置定时发布](features.md#定时自动发布朋友圈) |
| `wechat_action_admins` | `[]` | 可管理群设置和撤回消息的真实 `senderId`，空列表不授权任何人 |
| `admin_token_file` | `/run/secrets/wechat-admin-token` | 管理凭据文件，用于面板扫码登录、资料修改、个人二维码、群管理、好友申请写操作、联系人标签写操作和创建收藏笔记 |
| `enable_friend_requests` | `false` | 启用微信好友管理工具与好友申请通知，Native v2.7.1 起可用。Native v4.1.0 起也开启联系人标签工具，v4.2.0 起支持企微名片加好友及新增联系人资料字段 |
| `enable_contact_cards` | `true` | 启用原生名片工具，需 Native v3.9.0 或更高版本。收到名片时保持静默 |
| `enable_music_cards` | `false` | 启用歌曲页链接分享和 AstrBot `Music` 组件发送。按歌名点歌需要[配合第三方音乐插件](features.md#配合点歌插件发送音乐卡片)。推荐 Native v4.7.1，最低 v4.2.0 |
| `contact_card_context_ttl_seconds` | `300` | 近期名片定位时限，范围 1–300 秒 |

群昵称/群改名需要单独配置 `admin_token_file`，且 Native Token 具有目标账号的 `admin` scope。
使用同机 Docker 示例时，填写 `/run/secrets/wechat-admin-token`。[签发并保存管理 Token](deployment.md#签发并保存管理-token)
未配置时这两项返回“权限配置尚未准备好”，不会把原有 read/send Token 升级或用于群管理。
撤回使用原有 read/send 凭据，读工具关闭不影响已授权撤回所需的内部目标读取。
管理工具仅在写功能开启时初始化客户端；面板登录按需读取同一管理凭据。
凭据文件必须挂载到 AstrBot 容器内，勿将 Token 写入版本库。

工具示例、授权范围、回执处理和验收状态见[当前聊天工具](features.md#当前聊天工具native-v151)。

## 微信语音收发

使用默认的 `astrbot` 模式时，要让机器人听懂语音并用语音回复，需要在 AstrBot 中分别配置 **Speech to Text（STT/ASR，语音转文字）**
和 **Text to Speech（TTS，文字转语音）** 服务提供商，并在机器人使用的配置中启用、选择对应服务。
只需要识别收到的语音时，配置 STT 即可；需要将回复合成为语音时，再配置 TTS。

Native v4.15.0 起，可以将 `voice_transcription_provider` 设为 `wechat`，无需另配 STT。音频会交给微信识别，转写结果保存在 Native 消息中。使用 `wechat_fallback` 时请同时配置 AstrBot ASR，供微信识别失败时使用。

推荐使用作者的两个开源项目，在本地部署语音服务。两者均支持 CPU 运行和 Docker Compose 部署：

| 用途 | 推荐项目 | 接口与配置示例 |
| --- | --- | --- |
| STT：将收到的微信语音转成文字 | [funasr-openai-stt](https://github.com/neozhu/funasr-openai-stt) | 基于 FunASR SenseVoiceSmall，支持中文、英文和中英混合语音。OpenAI 兼容 Base URL 为 `http://<服务地址>:8000/v1`，模型可填 `whisper-1`，API Key 使用服务端 `ASR_API_KEYS` 中配置的密钥。 |
| TTS：将机器人的文字回复合成为语音 | [kokoro-speech-service](https://github.com/neozhu/kokoro-speech-service) | 基于 Kokoro-ONNX，提供 `POST /v1/audio/speech`。Base URL 为 `http://<服务地址>:48731/v1`，API Key 与服务端 `TTS_API_KEY` 一致，音频格式选择 `wav`；音色按服务支持的列表选择，项目默认示例为英文音色 `af_sarah`。 |

1. 按各项目 README 部署服务、下载模型并设置 API Key。
2. 在 AstrBot 中添加 OpenAI 兼容的 STT、TTS 提供商，分别填写上表中的服务地址和密钥。
   在机器人使用的配置中开启语音转文字、文字转语音，并选择刚添加的提供商。
3. TTS 建议设置 `provider_tts_settings.use_file_service: false`，让插件直接读取 AstrBot 生成的本地音频文件。
   先在私聊中发送一条微信语音测试识别，再测试语音回复。

上表端口使用各项目的默认配置。`<服务地址>` 必须能从 AstrBot 访问；Docker 部署时，
`127.0.0.1` 指向 AstrBot 容器自身。采用同机 Docker 指南的 host 网络部署时，可用它访问同一主机上的服务。
服务部署在其他容器或主机时，填写可达的容器服务名或主机地址。模型下载和完整参数见对应项目 README。
