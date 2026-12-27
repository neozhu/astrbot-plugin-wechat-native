# agent-wechat v4.17.0、v4.18.0 对 AstrBot 插件的影响

本文基于 [v4.17.0](https://github.com/thisnick/agent-wechat/releases/tag/v4.17.0) 与 [v4.18.0](https://github.com/thisnick/agent-wechat/releases/tag/v4.18.0) 官方发布说明及当前插件源码（`0.4.30`，[metadata.yaml](../metadata.yaml) 当前推荐 Native `v4.16.0`）整理，记录开发前的新增能力与适配建议，尚未做真实微信账号验收。前序版本分析见[v4.15.0 / v4.16.0 分析](agent-wechat-v4.15-v4.16.md)和[适配规格](SPEC-native-v4.15-v4.16-adaptation.md)。

## 一、两个版本新增了什么

### 1. [v4.17.0](https://github.com/thisnick/agent-wechat/releases/tag/v4.17.0)（2026-12-26）

| 领域 | 主要变化 | 上游 PR |
| --- | --- | --- |
| 公众号读写与管理 | 列表、详情、刷新与聚合文章流（`/official-accounts`、`/official-accounts/feed`，支持中文拼音/全角/本地正文搜索）；多图文推送支持读取次条文章（`GET /messages/{id}/article?item=<N>`）；精确 ID 搜索、关注/取关、星标/取消星标及置顶/免打扰修复；自定义菜单查询、幂等点击与订阅通知设置读取 | [#1493](https://github.com/thisnick/agent-wechat/pull/1493)、[#1494](https://github.com/thisnick/agent-wechat/pull/1494)、[#1497](https://github.com/thisnick/agent-wechat/pull/1497)、[#1521](https://github.com/thisnick/agent-wechat/pull/1521) |
| 个人 24 小时微信状态 | 新增 `/profile/status` 与 `/profile/status/icons`，支持查看、设置（显式可见范围、受众预览、幂等键）、清除个人状态及列出可用图标 | [#1490](https://github.com/thisnick/agent-wechat/pull/1490) |
| 收藏与朋友圈本地搜索 | 纯本地文本搜索（`GET /favorites?search=...&starred=true\|false`、`GET /moments?search=...`），支持中文/全角/联系人拼音匹配及覆盖率元数据（`scanComplete`、`synced`、`pendingDetailsCount`、`savedCount`、`partial`）；同步删除的朋友圈动态从列表隐藏、按 ID 返回已删除并拒绝互动/媒体读取 | [#1516](https://github.com/thisnick/agent-wechat/pull/1516)、[#1523](https://github.com/thisnick/agent-wechat/pull/1523) |
| 消息搜索流式扫描 | `GET /messages?search=...` 和 `GET /threads/{thread}/messages?search=...` 改为按 `sort_seq` 流式扫描，受行数/字节数上限控制，返回加密游标与 `scanComplete`（单个窗口可能 `items: []` 但 `scanComplete: false`） | [#1526](https://github.com/thisnick/agent-wechat/pull/1526) |
| 消息安全检查与小程序只读字段 | 持久化 `<sysmsg type="secmsg">` 结果并在 `NativeMessage.security` 与 `message.updated`（`change: "security_checked"`）中暴露；单条消息详情 `GET /messages/{id}` 新增可选 `miniProgram`（`appId`、`appUsername`、`pagePath`、`hasShareToken`，不含分享 token） | [#1515](https://github.com/thisnick/agent-wechat/pull/1515)、[#1545](https://github.com/thisnick/agent-wechat/pull/1545) |
| 系统通知、提醒卡片与拒绝码 | 群改名/邀请/扫码入群模板通知和带链接系统提示（如被禁言）可读为系统消息文本（`type: 10000`，允许空 `senderId`）；到期消息提醒卡片解析为 `template_notification` 并附带可选 `reminder` 字段；文本与媒体发送被微信拒绝时额外暴露微信原始 `serviceCode` | [#1520](https://github.com/thisnick/agent-wechat/pull/1520)、[#1525](https://github.com/thisnick/agent-wechat/pull/1525)、[#1550](https://github.com/thisnick/agent-wechat/pull/1550) |
| 底层可靠性与媒体质量 | 升级 Native 后自动受益：视频播放副本 2 分钟内最长边提升至 1280px、合规视频免重编、HDR 转 BT.709、坏视频自动修复；原图按 MD5 复用修复 `404 media_not_cached`；多图/视频集发送中断后安全阶段自动原位重试；daemon 重启暂停并续传准备中的媒体/表情任务；`agent/media` 权限自动收敛与防符号链接（`409 media_storage_unsafe`） | [#1496](https://github.com/thisnick/agent-wechat/pull/1496)、[#1499](https://github.com/thisnick/agent-wechat/pull/1499)、[#1512](https://github.com/thisnick/agent-wechat/pull/1512)、[#1519](https://github.com/thisnick/agent-wechat/pull/1519)、[#1542](https://github.com/thisnick/agent-wechat/pull/1542)、[#1549](https://github.com/thisnick/agent-wechat/pull/1549) |
| 高级逃生舱 `/unsafe/*` | 新增需显式开启的 `unsafe-rpc`（原始短链 RPC）、`unsafe-read`（未识别推送 SSE 流与原始消息读取）和 `unsafe-save`（本地投影消息 `origin: "unsafe_local"`），OpenClaw 网关已明确拦截 `/unsafe/*` | [#1524](https://github.com/thisnick/agent-wechat/pull/1524)、[#1529](https://github.com/thisnick/agent-wechat/pull/1529)、[#1533](https://github.com/thisnick/agent-wechat/pull/1533) |
| 仅桌面端 / 音视频通话 | 群置顶与群管理桌面 UI、联系人描述/备注图 UI、消息提醒与批量撤回 UI、OmniSearch 扩展、视频通话方向与录屏旋转修复（与本插件无直接接口耦合） | [#1508](https://github.com/thisnick/agent-wechat/pull/1508)、[#1510](https://github.com/thisnick/agent-wechat/pull/1510)、[#1511](https://github.com/thisnick/agent-wechat/pull/1511)、[#1513](https://github.com/thisnick/agent-wechat/pull/1513)、[#1531](https://github.com/thisnick/agent-wechat/pull/1531)、[#1540](https://github.com/thisnick/agent-wechat/pull/1540)、[#1543](https://github.com/thisnick/agent-wechat/pull/1543)、[#1544](https://github.com/thisnick/agent-wechat/pull/1544) |

### 2. [v4.18.0](https://github.com/thisnick/agent-wechat/releases/tag/v4.18.0)（2026-12-26）

| 领域 | 主要变化 | 上游 PR |
| --- | --- | --- |
| 微信 ClawBot 会话（`*@weclaw`） | 支持收发文本、图片、普通画质视频、≤25 MB 文件和语音；拒绝引用回复、合并转发、媒体集、>25 MB 文件与原画视频（返回 `clawbot_send_unsupported`）。上游 OpenClaw 明确规定 **Agent 永不自动回复 ClawBot**。全局限制：所有会话发送超过 **64 KiB** 的文本会明确拒绝并提示过长 | [#1558](https://github.com/thisnick/agent-wechat/pull/1558) |
| 通知细化与大通讯录性能 | 细化转账/红包/小程序/公众号通知文案；公众号推文不再弹桌面通知；线程刷新与多页通讯录重载解耦（后端同样受益） | [#1554](https://github.com/thisnick/agent-wechat/pull/1554)、[#1556](https://github.com/thisnick/agent-wechat/pull/1556)、[#1564](https://github.com/thisnick/agent-wechat/pull/1564) |

## 二、适配与整合建议

### P0 · 兼容性与防御适配（优先实施，改动小）

| 项 | 涉及模块 | 现状与建议 |
| --- | --- | --- |
| 禁止自动回复微信 ClawBot（`*@weclaw`） | [adapter.py](../adapter.py)、[tool_support.py](../tool_support.py) | `adapter.py` 私聊准入仅判断 `not thread.endswith("@chatroom")`，未配置 `allowed_users` 时可能误回复 `*@weclaw` 引发互聊循环，且引用回复会触发 `clawbot_send_unsupported`。应在准入阶段直接忽略 `thread.endswith("@weclaw")` / `senderId.endswith("@weclaw")`，并在敏感工具上下文校验中同步排除 `@weclaw`。 |
| 适配消息搜索 `scanComplete` 与空扫描窗口 | [history_tools.py](../history_tools.py) | 当前返回值未透出 `scanComplete`。遇到 v4.17.0 流式扫描的空窗口（`items: []` 但 `nextCursor` 非空且 `scanComplete: false`）时，模型易误判“无历史记录”。建议透出 `scanComplete` 并在文案中提示可继续翻页，或按需增加有界空窗续扫（如最多 2–3 次）。 |
| 补齐新安全错误码、64 KiB 限制与 `serviceCode` 诊断 | [native_client.py](../native_client.py) | `_SAFE_CODES` 尚未收录 `clawbot_send_unsupported`、`media_storage_unsafe` 及文本超 64 KiB 错误码，会被清洗成泛化 `request_failed`。建议补齐安全码；在文本发送前按 64 KiB UTF-8 上限做保护/提示，并在脱敏日志中记录 `serviceCode` 便于排查微信侧拒绝原因。 |

> 注：`origin: "unsafe_local"`（[#1533](https://github.com/thisnick/agent-wechat/pull/1533)）与 `message.updated` 的 `security_checked`（[#1545](https://github.com/thisnick/agent-wechat/pull/1545)）当前在 [adapter.py](../adapter.py) 中已分别被 `origin != "live"` 和 `change == "file_upload_completed"` 条件安全忽略，无需额外改动。

### P1 · 高价值、低改动增强

| 项 | 涉及模块 | 建议方案 |
| --- | --- | --- |
| 多图文推送次条文章读取 | [article_tools.py](../article_tools.py)、[native_client.py](../native_client.py) | 为 `wechat_read_article` 增加可选 `item: int = 0`，透传 `GET /messages/{id}/article?item=<N>`，让 AI 可读取多图文转发卡片的第 2、3 篇；对旧版 Native 做好兼容降级。 |
| 历史查询展示系统通知文本（`type: 10000`） | [history_tools.py](../history_tools.py) | 当前非 `1`/`49` 消息统一显示为 `[媒体消息]`。在保持同会话隔离与不改变准入规则的前提下，可将 `type == 10000` 且含非空 `body` 的消息输出为限长系统文本（如改群名、入群、禁言提示），并标记为外部数据。 |
| 个人 24 小时微信状态 | [own_profile.py](../own_profile.py)、[profile_tools.py](../profile_tools.py) | 现有「账号管理 → 个人资料」已具备完整 Admin Token 校验与 KV 意图保护。可优先在面板个人资料区增加查看、设置（图标、显式可见范围与受众预览）和清除；如开放给 AI，沿用 `profile_management_mode` 管理员私聊开关及幂等键机制。 |
| 收藏笔记检索与星标筛选 | [favorite_notes.py](../favorite_notes.py)、[native_client.py](../native_client.py) | 当前仅支持按已知 ID 取回笔记。建议复用管理员私聊权限，新增 `wechat_search_favorite_notes`（对接 `GET /favorites?search=...&starred=...`），只返回安全摘要并透出 `scanComplete`/`partial`，形成“存 → 搜 → 取”闭环。 |

### P2 · 按需排期扩展

- **公众号只读聚合流与搜索**（[#1493](https://github.com/thisnick/agent-wechat/pull/1493)、[#1521](https://github.com/thisnick/agent-wechat/pull/1521)）：面向管理员私聊的“每日公众号资讯摘要 / 历史文章搜索”场景，先开放只读查询（列表与文章流搜索）；关注/取关与菜单点击等强副作用写操作待明确需求后再单独评审。
- **朋友圈本地搜索**（[#1523](https://github.com/thisnick/agent-wechat/pull/1523)）：按需在管理员私聊开放检索，严格限制返回摘要长度与隐私边界。
- **安全检查提示与小程序只读元数据**（[#1515](https://github.com/thisnick/agent-wechat/pull/1515)、[#1545](https://github.com/thisnick/agent-wechat/pull/1545)）：可在 [history_tools.py](../history_tools.py) 按需展示 `NativeMessage.security` 风险提醒，或在单条详情读取时透出小程序 `appId`、`appUsername`、`pagePath`（不暴露分享 token）。

### 不建议整合进插件

- **`/unsafe/*`（`unsafe-rpc` / `unsafe-read` / `unsafe-save`）**（[#1524](https://github.com/thisnick/agent-wechat/pull/1524)、[#1529](https://github.com/thisnick/agent-wechat/pull/1529)、[#1533](https://github.com/thisnick/agent-wechat/pull/1533)）：高危协议逃生舱，容易引入同步冲突、降级故障和安全边界破坏；上游 OpenClaw 网关亦默认拦截 `/unsafe/*`。
- **音视频通话与桌面端专属 UI 特性**（[#1508](https://github.com/thisnick/agent-wechat/pull/1508)、[#1510](https://github.com/thisnick/agent-wechat/pull/1510)、[#1511](https://github.com/thisnick/agent-wechat/pull/1511)、[#1513](https://github.com/thisnick/agent-wechat/pull/1513)、[#1531](https://github.com/thisnick/agent-wechat/pull/1531)、[#1543](https://github.com/thisnick/agent-wechat/pull/1543)、[#1544](https://github.com/thisnick/agent-wechat/pull/1544)）：超出 AstrBot 平台适配器职责。
- **与 ClawBot 双向对话集成**（[#1558](https://github.com/thisnick/agent-wechat/pull/1558)）：受协议能力限制且违背上游防循环设计，仅需在 P0 做防御屏蔽。

## 三、建议推进顺序

1. **第一批（兼容性与防踩坑）**：完成 P0 三项（屏蔽 `*@weclaw`、透出/适配 `scanComplete`、补齐新错误码与 64 KiB 保护及 `serviceCode` 脱敏日志），并在 [metadata.yaml](../metadata.yaml) 与相关文档中更新推荐 Native 版本至 `v4.18.0`。
2. **第二批（高性价比小迭代）**：落地 P1 四项（多图文 `item` 参数、历史 `type: 10000` 系统消息文本、收藏关键词搜索与星标筛选、面板个人资料 24 小时微信状态）。
3. **第三批（按反馈评估）**：根据使用需求评估公众号只读聚合流/搜索、朋友圈本地搜索，以及[v4.15.0 / v4.16.0 适配规格](SPEC-native-v4.15-v4.16-adaptation.md)中未排期的 P2 项（消息提醒、联系人描述/备注图等）。
