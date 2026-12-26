# agent-wechat v4.15.0、v4.16.0 对 AstrBot 插件的影响

本文记录开发前的差异。已实现范围见[适配规格](SPEC-native-v4.15-v4.16-adaptation.md)。

建议优先补齐撤回、发送回查和文章读取的错误处理。新增功能优先考虑当前群置顶和可选微信语音转写。两版发布说明均未要求插件迁移自己的 SQLite 日志。分析时 [README](../README.md) 推荐 Native v4.10.0。本文只核对下面两版的增量，未覆盖中间版本，也未做真实账号验收。

## [v4.15.0](https://github.com/thisnick/agent-wechat/releases/tag/v4.15.0)

### 现有功能

| 上游变化 | 插件影响与建议 |
| --- | --- |
| [单条撤回](https://github.com/thisnick/agent-wechat/pull/1412) | 多数消息的撤回时限为 2 分钟，文件为 3 小时。建议在 [Native 客户端](../native_client.py) 和 [撤回处理](../wechat_actions.py) 区分 `recall_window_expired`（超时）与 `not_eligible`（不支持）。以 Native 判定为准，避免按插件排队时间推算。 |
| [按幂等键查询发送结果](https://github.com/thisnick/agent-wechat/pull/1426) | 上游将 `idempotency_key_expired` 与 `not_found` 区分。插件的安全错误码列表尚未保留前者。过期无法证明从未提交，建议保留待核查状态，禁止换新键自动重发。 |
| [文章拦截提示](https://github.com/thisnick/agent-wechat/pull/1407) | 微信跳转到拦截页时返回 `article_blocked`。目前 [Native 客户端](../native_client.py) 的 `_SAFE_CODES` 会将此码替换为默认错误码，[文章工具](../article_tools.py) 的 `_ARTICLE_FAILURES` 也未列入它。建议两处同步补齐，在 [文章测试](../tests/test_article_tools.py) 验证只返回安全错误码，不建议重试。上游注明尚未用真实文章确认。 |
| [表情发送恢复](https://github.com/thisnick/agent-wechat/pull/1481)、[媒体任务并发修复](https://github.com/thisnick/agent-wechat/pull/1424) | 微信已接受但尚未写入聊天的表情，Native 可在七天内于启动或登录时补记。建议验证中断后恢复时不会重复发送。[表情服务](../sticker_service.py) 仍应按原凭据核对结果，无法确认时保留 `needs_review`。 |
| [位置消息与坐标](https://github.com/thisnick/agent-wechat/pull/1416) | 位置消息、收藏和朋友圈地点的经纬度按 WGS-84 读取。中国大陆的微信原始值另见 `wechatLatitude`、`wechatLongitude`。将来接入位置发送时，直接使用微信坐标应声明 `gcj02`，避免二次转换。 |

### 可选扩展

对照[已注册工具](../main.py)和[功能说明](features.md)，以下能力需要显式接入。

- [批量撤回](https://github.com/thisnick/agent-wechat/pull/1413)允许同一会话一次最多撤回 100 条。任一条超时会阻止整批撤回，提交后各条结果仍可能不同。建议保留现有单条 `wechat_recall_own_message`，若扩展批量操作，逐条核对归属并记录结果。
- [群置顶](https://github.com/thisnick/agent-wechat/pull/1403)适合先开放当前群的只读列表。最多置顶五条，写入时应默认禁止替换最早一条。[群管理员和入群审批](https://github.com/thisnick/agent-wechat/pull/1433)涉及群主权限，应沿用[群管理操作](../wechat_actions.py)的独立管理凭据和授权检查。
- [微信语音转写](https://github.com/thisnick/agent-wechat/pull/1440)会把音频提交给微信并保存结果。[翻译](https://github.com/thisnick/agent-wechat/pull/1441)也会写入消息，切换语言会覆盖原译文。建议保留 AstrBot ASR 默认流程，将微信处理设为显式选择。
- [朋友圈置顶和收藏星标](https://github.com/thisnick/agent-wechat/pull/1405)分别要求 `send` 和 `admin` 权限。建议沿用[朋友圈](../moments.py)和[收藏笔记](../favorite_notes.py)的管理员私聊入口，首版只操作可核实归属的本人动态和当前私聊保存的笔记。
- [联系人描述和备注图片](https://github.com/thisnick/agent-wechat/pull/1415)建议先接管理员私聊中的文字描述，图片另做类型和大小校验。[标未读](https://github.com/thisnick/agent-wechat/pull/1410)会同步到其他设备，[微信消息提醒](https://github.com/thisnick/agent-wechat/pull/1436)列表包含手机设置的提醒，建议限制到当前会话，避免向群聊公开账号级数据。
- [小程序信息和包下载](https://github.com/thisnick/agent-wechat/pull/1404)可按 AppID 查询。聊天场景建议只展示名称、简介和版本，暂不开放包下载。

## [v4.16.0](https://github.com/thisnick/agent-wechat/releases/tag/v4.16.0)

[上游分库](https://github.com/thisnick/agent-wechat/pull/1488)将公众号、服务、通知和企业类新消息写入 `message/biz_message_0.db`。旧消息仍可留在 `message/message_0.db`，Native 负责跨库查询、分页、去重、撤回和修复。插件通过 [HTTP 客户端](../native_client.py)读取历史，[本地状态库](../state.py)无需跟随分库。建议用同一会话升级前后的消息验证跨页无重复、无遗漏，并核对搜索和撤回结果。

其余两项分别涉及 [OpenClaw 实时语音](https://github.com/thisnick/agent-wechat/pull/1487)和[桌面端刷新后保留草稿及发送状态](https://github.com/thisnick/agent-wechat/pull/1485)，未涉及本插件的 AstrBot 接口。
