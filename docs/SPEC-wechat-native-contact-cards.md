# Development Spec — WeChat Contact Card Support

## 1. Overview

**Project:** neozhu/astrbot-plugin-wechat-native

**Target:** agent-wechat v3.9.0+

为 AstrBot 微信平台适配器增加原生微信名片支持，包括名片接收、解析、发送及通过名片添加好友。

参考：

- https://github.com/thisnick/agent-wechat/releases/tag/v3.9.0
- https://github.com/thisnick/agent-wechat/pull/871
- https://github.com/thisnick/agent-wechat/blob/v3.9.0/packages/openclaw-extension/src/native-contact-card-tool.ts

## 2. Functional Requirements

### FR-01 — Receive Contact Cards

支持群聊及私聊中的以下消息类型：

| Type | Description |
|---|---|
| 42 | Personal / Official Account Card |
| 66 | WeCom Contact Card |
| 67 | WeCom Customer Support Card |

根据 `summary.kind == "contact_card"` 识别有效名片。

支持读取以下字段（均按 API 实际返回处理）：

- cardKind
- nickname
- username
- alias
- region
- contactId
- organization
- verified
- certInfo
- isSelf
- avatarAvailable

处理规则：

- 收到名片时被动保存消息索引及必要摘要。
- 不自动触发 LLM。
- 不自动回复名片发送者。
- 不自动发送好友申请。
- 不主动下载名片头像。
- 复用现有消息去重、撤回及会话访问控制机制。
- 不将原始 XML、ticket、recipientRef 注入 LLM 上下文。

### FR-02 — Send Contact Cards

新增 LLM Tool：

```python
wechat_send_contact_card(
    contact_id: str = "self"
) -> str
```

功能：

- `self`：发送机器人当前登录账号的名片。
- `wxid_*`：发送指定微信联系人的名片。
- `gh_*`：发送指定公众号名片。

发送目标自动使用当前会话的 `threadId`，不允许 LLM 自行指定其他会话。

HTTP API：

```http
POST /v1/accounts/{account}/sends
```

Request：

```json
{
  "kind": "contact_card",
  "threadId": "<current_thread_id>",
  "contactId": "self"
}
```

要求：

- 使用具有 `send` scope 的 Token。
- 必须提供 `Idempotency-Key`。
- 复用现有 `_submit_send()` 和发送状态查询机制。
- 支持群聊和私聊。
- 拒绝将群聊 ID、陌生人临时 token、企业微信特殊 ID 作为名片联系人 ID。
- 普通用户只能发送机器人的自身名片。
- 发送其他联系人名片必须具备管理员权限。
- `accepted` 仅表示服务端接受发送，不代表对方客户端已成功显示。

用户示例：

- 发一下你的名片
- 我怎么加你微信好友？
- 把你的微信名片发给我
- 把张三的名片发到这个群里

最后一种场景需要管理员权限；联系人名称解析复用现有联系人搜索工具，不允许猜测联系人 ID。

### FR-03 — Read Contact Cards

新增 LLM Tool：

```python
wechat_read_contact_card(
    message_id: str = ""
) -> str
```

名片定位顺序：

1. 显式指定的名片 message_id。
2. 当前用户消息引用的名片。
3. 当前会话中由当前请求者发送的近期名片。

第三种方式仅在最近 5 分钟内存在唯一有效候选名片时使用。如果存在多个候选，提示用户引用具体名片。

禁止跨账号、跨会话读取。

HTTP API：

```http
GET /v1/accounts/{account}/messages/{messageId}
```

Tool Result 示例：

```json
{
  "status": "ok",
  "messageId": "<message_id>",
  "cardKind": "personal",
  "nickname": "张三",
  "alias": "zhangsan",
  "contactId": null,
  "isSelf": false,
  "canAddFriend": true
}
```

`canAddFriend` 根据单条消息详情中的名片类型、联系人关系及 recipientRef 可用性计算。

不得向 LLM 返回 recipientRef、原始 XML 或 antispam ticket。

用户示例：

- 这是谁的名片？
- 帮我看看这个人的微信号。
- 这个人已经是你的好友了吗？

无法确认好友关系时返回 unknown，不得根据昵称猜测。

### FR-04 — Add Friend from Contact Card

新增 LLM Tool：

```python
wechat_add_friend_from_card(
    message_id: str = "",
    message: str = ""
) -> str
```

仅允许具备现有好友管理权限的管理员执行。

执行流程：

1. 按 FR-03 规则定位名片。
2. 校验 accountId、threadId、messageId、消息类型及撤回状态。
3. 拒绝添加自身名片及非个人名片。
4. 如果已匹配为现有好友，直接返回已有好友状态。
5. 重新读取单条消息详情，获取最新 recipientRef。
6. 验证好友申请内容。
7. 复用现有 Friend Request Service 发送好友申请。
8. 保存操作结果并查询 Native Operation 状态。

HTTP API：

```http
POST /v1/accounts/{account}/contact-requests
```

Request：

```json
{
  "recipientRef": "<opaque_reference>",
  "message": "你好，很高兴认识你。"
}
```

要求：

- 使用 `admin` scope Token。
- 必须提供 `Idempotency-Key`。
- 名片添加来源 `scene = 17` 由 agent-wechat 底层处理。
- recipientRef 有效期为 600 秒，并绑定账号及登录会话。
- 不持久化 recipientRef。
- 不允许 LLM 提供或修改 recipientRef。
- 不允许根据昵称或临时 username 自行构造 recipientRef。
- 好友验证内容必须明确提供；缺少时提示补充，不自动发送。
- 已提交或状态未知的申请不得重复提交。
- 保留现有好友申请通知、查询及接受流程。

现有 `friend_requests.py` 对 recipientRef 依赖搜索引用缓存，需要扩展内部引用来源，支持由已验证名片消息生成的引用，同时保留原有安全校验。

用户示例：

- 添加这位好友，验证消息写“你好，我是阿拉蕾”。
- 帮我加一下刚才发给你的这个人，告诉他我是群里的机器人。

### FR-05 — Quote and Context Support

支持以下交互：

**Scenario A — Quote**

用户引用一张名片，并发送：

> @机器人 添加这位好友。

通过现有消息索引及 quote 信息定位原始名片。

**Scenario B — Recent Card**

用户发送一张名片，随后发送：

> @机器人 这是谁？

允许使用当前请求者在同一会话中的唯一近期名片。

实现要求：

- 复用 `state.find_message_id()`。
- 校验原始消息的 accountId、threadId、serverId、senderId。
- 拒绝已撤回、跨会话或无法定位的名片。
- 不允许将群内其他用户发送的近期名片作为隐式默认目标。
- 如果微信客户端或 Native API 无法提供有效名片引用信息，则提示用户重新发送名片，不进行猜测。

## 3. Configuration

在现有配置结构中新增：

| Key | Type | Default |
|---|---|---|
| enable_contact_cards | boolean | true |
| contact_card_context_ttl_seconds | integer | 300 |

`enable_contact_cards = false` 时：

- 不处理名片专用逻辑。
- 不注册到当前 LLM 请求的名片 Tools。
- 不影响已有好友管理、普通消息及媒体功能。

权限继续使用插件现有的管理员及会话访问配置，不新增独立管理员名单。

好友管理功能未启用或 Admin Token 不可用时，不提供添加好友 Tool。

## 4. Permission Matrix

| Operation | Normal User | Admin |
|---|---|---|
| Read permitted contact card | Yes | Yes |
| Send self card | Yes | Yes |
| Send other contact card | No | Yes |
| Add friend from card | No | Yes |
| Cross-chat access | No | No |
| Automatically add friend | No | No |

所有操作均需通过现有会话访问控制。

Tool 可见性过滤不能代替执行阶段的权限校验。

## 5. Technical Implementation

### 5.1 native_client.py

新增：

```python
async def send_contact_card(
    self,
    thread: str,
    contact_id: str,
    key: str
) -> dict:
    ...
```

复用现有：

- `_submit_send()`
- `send_by_key()`
- `message()`
- `send_contact_request()`
- `operation()`
- `contact_mutation_by_key()`

不得重复实现 HTTP 请求、重试和认证逻辑。

### 5.2 contact_card_tools.py

建议新增独立模块，用于管理：

- 名片消息识别。
- 名片上下文解析。
- 名片摘要构建。
- 名片发送操作。
- 名片来源的权限及身份校验。
- Tool 调用入口。

好友申请实际执行继续委托给现有 Friend Request Service。

### 5.3 adapter.py

在现有 unsupported_message_type 判断之前处理名片消息。

名片消息应进入被动消息处理流程：

- 保存必要消息索引。
- 更新近期名片上下文。
- 不进入普通 LLM 消息分发。
- 保留原有会话过滤、时间检查及消息去重逻辑。

### 5.4 friend_requests.py

扩展现有 Friend Request Service：

- 支持经过服务端验证的名片引用来源。
- 复用 `_mutation_lock`。
- 复用现有操作状态存储。
- 复用已有好友申请的权限检查及幂等机制。
- 区分搜索引用和名片引用的失效提示。

不要为了支持名片而删除原有 recipientRef 来源校验。

### 5.5 main.py

注册三个 LLM Tools：

- wechat_send_contact_card
- wechat_read_contact_card
- wechat_add_friend_from_card

复用 `@filter.llm_tool` 及现有 Tool Context。

扩展 `scope_friend_tools()` 或现有 Tool Filtering 机制：

- 非 WeChat Native 会话不暴露名片 Tools。
- 无好友管理权限时不暴露添加好友 Tool。
- 名片功能关闭时不暴露相关 Tools。

V1 不额外增加 Slash Commands。

### 5.6 state.py

优先复用现有消息索引及状态存储。

近期名片上下文按以下维度隔离：

```text
account_id + thread_id + sender_id
```

保存：

- message_id
- server_id
- sender_id
- received_at
- card summary

禁止保存 recipientRef 和原始 ticket。

上下文必须具有 TTL 和容量限制，并在账号切换、退出登录、消息撤回或适配器关闭时清理。

如果现有消息索引足够支持需求，则不新增数据库表。

## 6. Idempotency and Error Handling

使用稳定的逻辑操作标识生成 Idempotency-Key。

对于好友申请：

- 使用可确认的稳定联系人标识去重。
- 无稳定联系人标识时，使用账号及原始名片消息 ID 去重。
- 不允许使用每次重新生成的 recipientRef 作为唯一去重依据。

不同名片可能代表同一陌生人；无法确定身份时不得声称实现全局联系人去重。

对于发送超时或结果未知的操作：

- 使用原始 Idempotency-Key 查询。
- 不生成新的 Key 自动重发。
- 不向用户报告未经确认的成功结果。

统一业务状态：

| Status | Description |
|---|---|
| ok | 名片读取成功 |
| accepted | 名片发送已被服务端接受 |
| submitted | 好友申请已提交 |
| already_contact | 已是好友 |
| already_submitted | 已存在已提交的申请 |
| card_not_found | 未找到有效名片 |
| ambiguous_card | 存在多个候选名片 |
| card_not_actionable | 名片不支持添加好友 |
| stale_reference | 名片引用失效 |
| permission_denied | 权限不足 |
| unsupported_version | 当前服务版本不支持 |
| needs_review | 操作结果不确定 |
| failed | 操作失败 |

以上为插件业务状态，Native API 原始状态应通过现有机制映射，不直接假定名称一致。

## 7. Compatibility

- Target agent-wechat v3.9.0 and above.
- 保留旧版本 agent-wechat 的现有功能。
- 旧版本不支持名片时，友好返回 unsupported_version。
- 不因名片相关 API 不可用导致适配器启动失败。
- 不将普通 HTTP 404、403 或网络异常一律判断为版本不兼容。
- 不修改现有好友搜索、好友申请及消息发送接口签名。

## 8. Testing

保持测试简单，使用现有 pytest 和 Mock Native Client，不引入新的测试框架。

新增核心测试：

| Test | Expected Result |
|---|---|
| Receive card in private/group chat | 缓存成功，不触发 LLM |
| Send self card in private/group chat | 正确的 threadId 和 contactId |
| Read quoted/recent card | 返回安全名片摘要 |
| Add friend from personal card | 获取最新 recipientRef 并提交 |
| Add existing contact | 不重复发送申请 |
| Missing/expired recipientRef | 安全失败 |
| Unauthorized operation | 拒绝执行 |
| Cross-chat/recalled card | 拒绝读取或添加 |
| Duplicate request or timeout | 不重复提交 |
| Disabled feature / older version | 不影响已有功能 |

运行现有完整测试套件，确保无回归。

### Manual Acceptance Test

使用真实微信账号验证：

1. 私聊发送机器人的自身名片。
2. 群聊发送机器人的自身名片。
3. 私聊分享陌生人的个人名片给机器人。
4. 群聊分享陌生人的个人名片给机器人。
5. 引用名片并发送好友申请，确认对方实际收到申请。
6. 验证普通群成员无法要求机器人添加陌生好友。
7. 验证机器人收到名片时不会主动回复。

## 9. Out of Scope

本次不实现：

- 自动添加所有收到的名片。
- 批量添加好友。
- 跨群或跨账号分享名片。
- 自动关注公众号。
- 添加企业微信客服联系人。
- 名片头像下载或视觉识别。
- 新增独立名片管理 UI。
- 修改 agent-wechat 上游源码。

## 10. Definition of Done

- 三个 LLM Tools 可正常使用。
- 支持群聊及私聊中的名片接收与发送。
- 支持通过符合条件的个人名片提交好友申请。
- 名片接收不产生额外 LLM 请求。
- 权限校验、会话隔离、幂等及撤回处理完整。
- 不泄露 recipientRef 或敏感 ticket。
- 现有功能及测试无回归。
- 更新 README、配置说明及 CHANGELOG。
- 完成真实微信账号的基本端到端验收。

Implementation principle: Reuse existing infrastructure, keep changes minimal, and avoid unnecessary abstraction.
