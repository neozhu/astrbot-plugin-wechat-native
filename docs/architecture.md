# 架构说明

[返回 README](../README.md) · [部署](deployment.md) · [配置](configuration.md) · [功能使用指南](features.md) · [运维排错](operations.md)

## 运行边界

WeChat Native 是运行在 AstrBot 进程内的个人微信平台适配器。独立运行的 `agent-wechat-native` 守护进程负责微信协议、账号登录态及微信侧收发。插件通过 Native 的 `/v1` HTTP 和 SSE 接口获取事件、读取媒体、提交发送并查询回执。AstrBot 负责会话路由、指令、模型、STT/TTS、Agent 和工具调用。功能所需的 Native 版本随接口而异。[部署要求](deployment.md) · [各功能的版本要求](features.md)

[![WeChat Native 总架构图。微信客户端通过 Native 守护进程接入 AstrBot。插件消费 SSE、通过 HTTP 发送与核对回执，并将消息状态写入 SQLite。面板与后台监控使用独立的探测流程和 Plugin KV。](wechat-native-system-architecture.png)](wechat-native-system-architecture.png)

[可编辑的架构图源文件](wechat-native-system-architecture.html)

## 启动与事件恢复

1. AstrBot 加载插件时注册 `wechat_native` 平台适配器、指令、LLM 工具和面板路由。每个机器人实例独立读取配置和凭据，以服务地址、账号 ID 和 AstrBot 实例 ID 定位 SQLite 日志库。AstrBot 的 `client_self_id` 用于平台任务标识，插件用 `bot_self_id` 保存微信自身身份。
2. 每次连接都核对 Native 账号和 `/v1/status` 返回的 `serverId`。新状态库先读取最新游标并绑定服务器，从绑定时的最新事件之后开始消费。重连时使用已保存的游标，通过 `after` 和 `Last-Event-ID` 恢复 SSE。服务端身份变化、认证失败或游标过期时保留现场，由管理员检查。
3. SQLite 启动时恢复未完成记录。仍处于 `queued` 或 `submitting` 的记录通常转为 `needs_review`。已确认部分片段的消息可能转为 `partial`。动作和表情的恢复流程按原意图查回执，由发送或工具管线决定后续状态。[消息可靠性与状态](operations.md#消息可靠性及状态)

## 入站事件与会话

1. 收到 `message.committed` 后，适配器从 Native 读取消息，并核对账号、聊天和消息标识。文件上传完成的 `message.updated` 事件可触发补齐后的 PDF 处理。准入检查覆盖实时来源、入站方向、时间窗、撤回、自发消息、私聊与群聊白名单，以及会话触发策略。消息时间戳可领先本机时钟 60 秒或落后 5 分钟。
2. 适配器在同一 SQLite 事务内检查撤回墓碑、去重、记录接收结果并推进游标。普通文本交给 AstrBot 事件队列。启用媒体后，图片、语音、PDF 和符合条件的表情预览经异步任务下载和校验，再交给 AstrBot 处理。媒体任务受并发限制，并在异步工作后复查来源身份和撤回状态。[媒体识别细节](image-recognition.md) · [语音收发配置](features.md#微信语音收发)
3. `event.py` 将 Native 消息转换为 AstrBot 组件，并按账号和当前聊天生成会话标识。开启 `unique_session` 时再按发送者隔离。群模式 `mention` 要求 Native 返回真实 @（`mentions.state == "known"` 且 `mentions.self is True`）。`all` 为获准消息提供 AstrBot 唤醒标记。`probability` 也允许真实 @ 唤醒，其他获准消息沿用当前 AstrBot 会话的唤醒词和主动回复设置。`disabled` 关闭群回复。业务权限判断始终读取 Native 的真实 @ 元数据。[回复规则](configuration.md#回复规则)
4. `message.recalled` 写入撤回墓碑，并使关联的活动事件、待处理媒体任务、群聊摘要和近期消息缓存失效。发送提交前还会复查源消息、引用目标和相关摘要快照，缩小撤回与发送之间的竞态窗口。

## 出站发送与回执

1. AstrBot 的事件回复进入 `WeChatNativeEvent.send`。流式回复会先收集完整消息链。发送管线按顺序保留文本、图片、语音和视频，把引用与 @ 元数据放在首个文本片段中。显式发送、表情选择和其他会话发送也复用相应的循环门控、发送锁和回执流程。
2. 适配器串行处理片段，校验来源、引用与媒体。群聊 @ 可能先触发 Native 群成员缓存刷新。异步媒体下载或上传期间若发生撤回，提交前的复查会阻断相关发送。触发循环冷却时静默停止回复。
3. 每个片段在提交前先写入发送意图和幂等键。Native 通过 HTTP 接收发送请求，并返回发送回执或异步作业标识。超时或断连时按原键查回执，已知作业则按原标识轮询。`accepted` 表示 Native 已受理，最终消息是否抵达微信客户端仍需以微信侧为准。
4. 回执无法确认时保留 `needs_review`。已确认部分片段、后续失败或结果未知时保留 `partial`，并停止自动续发。SQLite 与 AstrBot 消息队列之间没有跨系统事务，进程崩溃时以保留可核查状态和避免重复提交为优先。[回执排障](operations.md#排查未确认回复只读)

## 指令、Agent 工具与后台功能

- **指令与 Agent 工具。** `main.py` 注册工具 Schema 和请求钩子。特性开关和授权决定当前请求可调用哪些工具。`tool_support.py` 从可信事件获取机器人、会话、发送者等上下文，并统一输出经清理的 JSON 结果。群管理等特权操作使用单独的 Native Admin 客户端。朋友圈定时发布还要通过该机器人的任务 ID 白名单。[工具与权限](features.md#当前聊天工具native-v151) · [定时发布](features.md#定时自动发布朋友圈)
- **会话功能。** 群聊摘要使用可撤回的有界内存快照，排行榜读取持久化活跃统计。表情功能管理本地表情索引、素材和发送回执。历史、联系人、群管理、公众号与朋友圈由各自的功能模块处理。
- **面板与探测。** AstrBot Plugin View 通过主机的插件路由访问 `connection_view.py`。连接检测使用 `probe_connection`，统计通过只读 SQLite 和 AstrBot 的用量统计聚合。两条路径直接读取配置，绕开适配器和可写 `StateStore` 的构造过程，以免触发崩溃恢复。
- **登录与通知。** 面板登录验证 Dashboard 管理员身份，并使用 Native Admin Token 查询或发起登录任务，由 Native 管理实际登录态。后台监控独立运行，使用 Plugin KV 记录绑定和事故状态，并通过 AstrBot 向已绑定的管理员私聊投递断线与恢复通知。绑定身份来自发起命令的管理员私聊。[面板与跨平台告警](operations.md#面板扫码登录与跨平台告警native-v230)

## 状态与生命周期

| 位置 | 作用 |
| --- | --- |
| SQLite 日志库 | 按服务、账号和实例记录服务身份、SSE 游标、消息状态、撤回墓碑、发送与操作回执，以及活跃统计。启用 WAL 和 `synchronous=FULL`。持久化内容限于状态、标识、摘要统计和功能索引。 |
| AstrBot Plugin KV | 保存登录任务标识、通知绑定和监控事故状态。二维码留在 Native 与已认证的 Dashboard 会话中。 |
| 内存与功能文件 | 内存保存群聊摘要快照、近期媒体索引和活跃任务。表情素材等功能文件由所属模块管理，与消息事务日志分开。 |

Native 客户端禁止 HTTP 重定向和环境代理，媒体读取与发送有大小、类型和地址检查。插件日志和错误结果使用受控字段与错误码。AstrBot 核心日志由主机配置管理。[主机日志设置](features.md#微信好友管理native-v271)

`track_send_task` 统一跟踪发送和调用发送管线的工具任务，由最外层调用管理嵌套任务的登记。停机时适配器取消并等待 SSE、媒体、发送和动作任务，清理活动事件与缓存，再关闭 HTTP 客户端和 SQLite。

## 代码入口

| 职责 | 模块 |
| --- | --- |
| 平台、指令、Agent 工具与路由注册 | [`main.py`](../main.py) |
| 配置、入站分发、会话转换与发送 | [`config.py`](../config.py) · [`adapter.py`](../adapter.py) · [`event.py`](../event.py) |
| Native 协议、媒体、持久化与回执 | [`native_client.py`](../native_client.py) · [`state.py`](../state.py) · [`forwarded_media.py`](../forwarded_media.py) |
| 聊天工具、权限、好友与朋友圈 | [`tool_support.py`](../tool_support.py) · [`history_tools.py`](../history_tools.py) · [`wechat_actions.py`](../wechat_actions.py) · [`friend_requests.py`](../friend_requests.py) · [`moments.py`](../moments.py) |
| 群聊摘要、排行、循环熔断与表情 | [`summary.py`](../summary.py) · [`group_ranking.py`](../group_ranking.py) · [`loop_guard.py`](../loop_guard.py) · [`sticker_service.py`](../sticker_service.py) |
| 面板、统计、登录、监控与告警 | [`connection_view.py`](../connection_view.py) · [`views/connection/`](../views/connection/) · [`panel_analytics.py`](../panel_analytics.py) · [`login_session.py`](../login_session.py) · [`connection_monitor.py`](../connection_monitor.py) · [`alert_binding.py`](../alert_binding.py) · [`alert_sender.py`](../alert_sender.py) |
