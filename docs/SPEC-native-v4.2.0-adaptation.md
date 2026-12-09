# Native v4.2.0 适配开发规格

插件已实现联系人标签回执恢复、公众号正文读取、企微名片与好友管理、联系人详情、音乐卡片与点歌。共 1,329 项自动化测试通过。真实微信账号与部署地的 Apple 曲库验收待完成。以插件 `0.4.8` 和 Native `v4.1.0` 为回归基线。公众号正文、企微新增能力和音乐卡片发送以 `v4.2.0` 为起点。

[Native v4.2.0 发布说明](https://github.com/thisnick/agent-wechat/releases/tag/v4.2.0) · [Native v4.2.0 OpenAPI](https://github.com/thisnick/agent-wechat/blob/v4.2.0/interfaces/http/openapi.json) · [v4.1.0 兼容性核查](agent-wechat-v4.1.0-compatibility.md)

## 通用行为约束

- 从受信的事件取得账号、会话和发起者，沿用 `tool_support.context`、现有工具开关和管理员身份判定。在执行阶段复核权限，工具可见性过滤只决定模型能看到哪些工具。
- 群聊遵循 `allowed_groups` 和 `group_reply_mode`。`mention` 要求 Native 确认真实 @机器人，`all` 沿用支持消息的唤醒流程，`probability` 使用当前群会话生效的 AstrBot 唤醒词和主动回复设置，`disabled` 保持静默。收到名片本身保持原有静默接收行为。
- 使用 Native `/status` 的版本信息选择有已知契约差异的分支。版本未知时保留旧请求格式，并根据实际回执保留未确认状态。鉴权失败、网络异常和普通资源 404 按实际原因反馈。
- 工具结果使用现有安全 JSON 结构。插件日志和数据库只保留核对业务状态所需的数据。Native 临时引用、票据、授权地址、正文、验证消息和原始响应仅在相应调用中处理。
- 发送或接受好友请求继续提交前记意图，并使用原始幂等键与操作 ID 核对不确定结果。群聊触发规则见 [AGENTS.md](../AGENTS.md)。

## 1. 联系人标签回执恢复

### 接口与版本分支

沿用 `wechat_set_contact_labels` 及管理员私聊权限。使用现有 `read` 客户端查询联系人，验证账号、联系人 ID 和 `privacyVersion`。提交使用该账号的 `admin` 客户端请求 `PATCH /v1/accounts/{account}/contacts/{id}`，发送完整的 `labelIds` 和读取到的 `expectedVersion`。空数组表示清除全部标签。

- Native v4.1.x 沿用发送 `Idempotency-Key` 和按原键查询的路径。v4.2.0 起 PATCH 由 Native 为每次尝试内部生成标识，插件继续使用自己的本地意图键去重，已知版本走无键 HTTP 请求。
- 获取操作 ID 后立即记录，后续使用现有查询路径按 ID 核验账号、操作类型和目标。在微信已受理而标签尚待同步时，明确反馈同步状态。
- 升级前的旧记录如果未获得操作 ID，保留一次原键查询的可能性，服务端可能仍保存升级前受理的操作。v4.2.0 之后的新记录使用下述状态回读路径。
- 对 `@openim` 联系人，在提交前提示企微联系人不支持普通微信标签。标签目录的创建、改名、删除继续按目录操作的回执契约处理。 [上游 #1121](https://github.com/thisnick/agent-wechat/pull/1121) · [上游 PATCH 实现](https://github.com/thisnick/agent-wechat/blob/v4.2.0/packages/native-client-rust/crates/wechat-api/src/contact_requests.rs#L130-L183) · [插件回执逻辑](../wechat_actions.py)

### 缺少操作 ID 时的恢复

1. **提交前记录本地意图。** 复用 `action_intents`。新标签意图将联系人 ID 摘要及按集合排序后的标签 ID 摘要纳入本地去重，摘要格式带版本前缀。兼容既有未排序摘要和原有本地状态。保留账号、实例、原触发消息和机器人身份绑定。
2. **超时或响应丢失。** 当前调用仍持有已核验的联系人 ID 时，按现有超时约束回读 `GET /contacts/{id}`。只使用明确存在、校验完整的标签 ID 列表，按集合与原意图比对。缺失的 `labels` 字段属于未知，只有明确的空数组可证明当前没有标签。
3. **两种可报告的结果。** 标签一致时标为目标状态已确认，用户文案为「当前联系人标签已符合请求」。回读失败或标签不一致时保留 `needs_review`，反馈「设置结果尚未确认」。标签一致仅证明读到的状态，操作 ID 和原始回执仍以实际获取的数据为准。
4. **重启后的延迟核对。** 后台继续按已知操作 ID 恢复。无 ID 且只保存了联系人摘要的意图，等管理员再次通过设置工具指定同一联系人，再用当前提供并校验过的联系人 ID 回读。旧摘要可以用精确的原参数验证，无法证明时保留待核查。禁止为后台恢复反查或遍历整个通讯录。
5. **明确重试。** 同一触发消息的重复调用只查询。新的管理员消息明确要求重试且能证明目标和标签集合与待核查意图一致时，允许以新的触发记录和新读取的 `expectedVersion` 发起一次同值设置。工具可追加默认关闭的 `retry_unconfirmed` 参数，工具说明要求用户明确授权才传 `true`。有操作 ID 且仍在处理中时继续核查原操作。原意图与新目标值不同或无法验证时保持待核查，避免覆盖未确认的修改。 [插件意图表](../state.py) · [现有测试](../tests/test_friend_requests.py)

## 2. 公众号正文读取

### 入口与目标定位

拟新增只读工具 `wechat_read_article(message_id: str = "")`，沿用 `enable_history_tools`、模型工具选择和当前会话的读取权限。也可指定当前会话历史工具返回的 Native 消息 ID。由用户明确发起读取，单独分享一张卡片仍按现有卡片展示流程处理。

| 会话 | 用法与预期 |
| --- | --- |
| 私聊 | 分享一张公众号文章卡片，引用它发「总结这篇文章」或「作者为什么这么说？」 |
| 群聊 · 仅 @ | 引用文章卡片，用微信原生方式 @机器人，再发送问题。 |
| 群聊 · 全部回复 | 引用文章卡片后直接提问。 |
| 群聊 · 由 AstrBot 判断是否回复 | 引用文章卡片后，按群会话生效的规则唤醒机器人，例如真实 @ 或有效唤醒词。 |
| 群聊 · 关闭或群不在白名单 | 保持静默，不读取正文。 |

- 有明确 ID 时用 Native 单条消息接口核验账号、会话、消息 ID 和撤回状态。省略 ID 时，从当前引用取得 `serverId` 与 `senderId`，通过 `state.find_message_id` 定位同会话原消息，并核对来源身份。无法定位时请用户重新分享并引用原卡片。
- 对已定位的原消息检查其结构化公众号文章链接。公众号域名必须准确为 `mp.weixin.qq.com`，接受 Native 能规范化的 HTTP(S) 原始链接。正文接口接收 Native 消息 ID，工具参数不接受 URL。跨账号、跨会话、已撤回或已失效的来源均应拒绝。
- 文章接口取原始卡片自身的链接。用户当前发出的引用消息仅用于定位，本次请求使用原卡片的 ID。正文读取回来后再次核对当前事件权限、原消息身份和撤回状态。 [公众号文章接口 #1089](https://github.com/thisnick/agent-wechat/pull/1089) · [上游原消息定位](https://github.com/thisnick/agent-wechat/blob/v4.2.0/packages/native-client-rust/crates/wechat-core/src/article.rs#L163-L175)

### 请求、结果与容量

使用账号 `read` 客户端请求 `GET /v1/accounts/{account}/messages/{id}/article`。由 Native 获取微信网页授权并读取页面。插件复用 HTTP 超时和响应大小检查，文章路由使用现有单消息级 **2 MiB** JSON 上限。工具返回 `messageId`、标题、可选作者、公众号、发布时间及受限的 Markdown 正文。正文保留可概述的文字和段落结构，媒体仅保留说明文本。工具输出省略地址字段与正文中可被再次请求的链接、媒体地址，并将正文视为不可信引用材料。

在 JSON 编码后检查现有 **16 KiB** 工具结果预算。超限时安全截断正文并标记 `truncated`，模型回答须反映只读取了有限内容。空正文、超出 HTTP 响应上限及 Native 拒绝分别给出安全反馈。区分 `article_link_required`、`article_unavailable`、`article_upstream_rejected`、来源失效和明确的低版本。正文及网页访问授权仅用于本次工具调用。 [上游正文结构](https://github.com/thisnick/agent-wechat/blob/v4.2.0/interfaces/http/openapi.json) · [插件安全结果编码](../tool_support.py)

## 3. 企微名片、好友管理与联系人详情

### 读取与申请

- 对 Native 确认为企微联系人且身份结尾为 `@openim` 的 `wecom` 名片，单消息详情提供有效 `recipientRef` 时，`wechat_read_contact_card` 可返回 `canAddFriend: true`。继续按现有规则过滤公众号、企微客服、照片号和自己的名片。名片读取结果只返回有界的公开摘要。
- `wechat_add_friend_from_card` 继续要求 `enable_contact_cards`、`enable_friend_requests`、管理员私聊和有效账号级 `admin` Token。管理员明确填写验证消息。复用同会话名片定位和当前账号的好友状态检查。提交前重新读取详情，核验名片类型、原始身份、撤回状态及当前登录代际，再使用新引用发送。
- 优先以 Native 返回、已确认身份的 `@openim` ID 计算目标摘要。缺少稳定 ID 时以账号和原始名片消息 ID 去重。首次提交前写入本地意图。不同名片确认指向同一企微身份时共用去重目标。引用内容本身不参与去重。
- 发送与接受仍使用 `/contact-requests` 和 `/contact-requests/{id}/accept`，继续带原 `Idempotency-Key`。验收时分别验证两条路径，企微接受申请需以实号结果确认。 [上游企微适配 #1070](https://github.com/thisnick/agent-wechat/pull/1070) · [现有名片规格](SPEC-wechat-native-contact-cards.md) · [插件好友流程](../friend_requests.py)

### 搜索与回执

- `wechat_search_contact(query, group_id="")` 保留现有调用可用性。管理员可在私聊中为确切的 `@openim` ID 指定一个同账号、允许访问的 `@chatroom`。校验目标群和成员后，将 `group_id` 作为 `groupId` 传给 Native。未指定群时由 Native 使用已保存的票据，`wecom_context_required` 提示补充来源，`wecom_contact_required` 提示核对账号类型。
- WeCom 搜索结果的现有 `recipientRef` 工具字段返回插件生成的短时选择句柄。后续发送工具在内存中按账号与管理员身份解析句柄，校验有效期后才取出 Native 引用。普通微信搜索和名片读取沿用各自既有工具契约。
- 已受理回执的 `result.wecomOutcome=added` 表示微信确认添加，若资料投影仍待同步则在提示中说明。`request_sent` 表示验证申请已提交，仍待对方处理。已确认成功的操作保存终态并禁止重复申请。暂缺可核实回执时保留 `pending` 或 `needs_review`，沿用原键检查。
- 企微标签编辑返回明确说明。联系人备注、移除、会话置顶或免打扰、企微隐私设置，以及收藏和朋友圈，分别评估后续开发范围。 [企微编辑契约 #1115](https://github.com/thisnick/agent-wechat/pull/1115) · [企微结果投影](https://github.com/thisnick/agent-wechat/blob/v4.2.0/packages/native-client-rust/crates/wechat-core/src/contact_wecom.rs#L477-L501)

### 联系人详情

拟新增 `wechat_get_contact_details(username, include_profile=False, refresh=False)`。沿用 `enable_friend_requests` 和管理员私聊权限。读取和刷新均使用当前账号的 `read` 客户端。

| 管理员在私聊中的请求 | 预期行为 |
| --- | --- |
| 「看看这个微信号是不是好友，备注和标签是什么」 | 按已确认的微信号或联系人 ID 读取单条详情。 |
| 「查一下张三的资料」 | 先用现有联系人列表按名字、备注或拼音查找。同名时列出有限候选，请管理员确认要查的账号。 |
| 「看看他的个性签名，以及是怎么加的好友」 | 按需返回资料字段。来源字段有明确枚举时显示如「通过名片添加」或「扫描二维码」。 |
| 「更新一下这个联系人的资料再看」 | 只刷新已确认的单个联系人。操作完成后回读详情。 |

- 工具使用精确的联系人标识调用 `GET /v1/accounts/{account}/contacts/{id}`，包含普通微信联系人与 `@openim` 企微联系人。核对当前账号、返回的 `id`、`username` 和删除状态。若只知道昵称，请先搜索并确认目标。联系人关系以 Native 的明确值为准，返回 `unknown` 时提示尚无法确认，联系人资料存在也不代表已经是好友。
- 默认返回显示名称、微信号或联系人 ID、备注、标签和好友关系。明确请求资料详情时，可附有界的地区、个性签名、性别、添加来源和添加时间。旧版、本地资料未同步或字段为空时，显示「暂无资料」。地区是联系人资料里保存的地区。企微扩展仅展示明确可识别的公司、职位等公开说明文本，电话号码、联系方式动作、图片地址和内部隐私版本字段留在 Native 层。
- 默认读取已保存的资料。仅在管理员明确要求刷新时，调用 `POST /v1/accounts/{account}/contacts/{id}/refresh`。通过返回的操作 ID 轮询并核对操作归属、类型和回执，确认完成后对同一目标重新 GET。达到等待上限时提示同步中，有旧资料时可标注为上次保存的结果。操作状态未知时保留原 ID 供核对，避免重复提交刷新。 [上游联系人资料 #1071](https://github.com/thisnick/agent-wechat/pull/1071) · [上游刷新入口](https://github.com/thisnick/agent-wechat/blob/v4.2.0/packages/native-client-rust/crates/wechat-api/src/actions.rs#L324-L331) · [现有联系人查询](../friend_requests.py)

## 4. 音乐卡片与点歌

### 卡片读取与链接发卡

- 复用现有链接卡片读取流程。识别普通歌曲类型 `49/3` 和音乐视频类型 `49/76`，从 `link.music` 提取有界的歌手和专辑字段。现有标题和歌曲页面链接继续使用链接卡片的校验规则。读取元数据无需访问流媒体地址。私聊和群聊沿用现有的历史、引用、撤回与唤醒规则。 [插件链接卡片处理](../event.py) · [Native 音乐卡片契约](https://github.com/thisnick/agent-wechat/pull/1087)
- 用户明确要求分享一首歌并提供歌曲页和标题时，`wechat_send_music_card` 向当前会话发送普通歌曲卡片。使用账号 `send` 权限，调用 `POST /v1/accounts/{account}/sends`，提交 `kind: music`、受信事件派生的 `threadId`、`title` 和歌曲页 `url`，可附已确认的歌手和封面。歌曲页须为有效 HTTP(S) 地址。首版发送普通歌曲类型 `3`，音乐视频类型 `76` 支持读取。
- 沿用发送锁、意图记录、原 `Idempotency-Key` 和回执核对。仅请求发卡片时，成功后只发送卡片。失败或状态不确定时给一条反馈，并沿用原键检查。复用原有会话工具权限与四种群聊触发规则，发卡片目的地始终为发起请求的当前会话。 [插件发送流程](../native_client.py) · [Native v4.2.0 OpenAPI](https://github.com/thisnick/agent-wechat/blob/v4.2.0/interfaces/http/openapi.json)

### 按歌名点歌

- 开启 `enable_music_cards` 和 `enable_music_search` 后，`wechat_search_music` 通过 Apple iTunes Search API 按歌名、歌手搜索。结果提供歌名、歌手、版本及该平台的歌曲页面。当前云环境对该接口的请求返回 403，部署地连通性和华语曲目覆盖均须实测。卡片打开搜索结果对应平台的歌曲页。 [曲库搜索接口](https://developer.apple.com/library/archive/documentation/AudioVideo/Conceptual/iTuneSearchAPI/Searching.html)
- 用户说「点一首周杰伦的《晴天》」时，唯一明确匹配可直接发卡片。存在同名或多个版本时，先展示有限的候选供用户选择。搜索和发送之间使用绑定账号、会话和发起者的短时选择 ID，发送时再校验候选有效性。单独询问信息只搜索，曲库不可用或无匹配时提示提供歌曲页链接。
- 群聊按当前模式唤醒后进入同一点歌流程。真人客户端验收先确认卡片正确显示并可打开歌曲页。微信内直接试听单独验证，只有曲库提供允许分享且实际可播的流地址时才附带 `dataUrl`。

## 验收

| 范围 | 自动化用例 | 真实微信账号核验 |
| --- | --- | --- |
| 标签恢复 | v4.1.x 原键恢复、v4.2.0 无键提交、按操作 ID 轮询、超时后相同或不同标签集合、明确清空与字段缺失、旧记录迁移、重启后延迟核对、重复调用和不同值保护 | 设置与清空普通好友标签。确认回执、同步后的标签与微信客户端一致 |
| 公众号正文 | 显式 ID、引用原卡片、仅分享保持原流程、跨会话和撤回拒绝、四种群聊触发模式、外域链接、长正文及两层容量限制、旧版和错误码 | 私聊和已授权群聊引用同一公众号卡片。核对标题、作者、正文摘要与实际文章 |
| 企微好友 | 有效名片引用与缺失票据、群成员来源验证、用户越权、引用过期、已是好友、`added` 与 `request_sent`、接受申请、重复和断线恢复、普通微信申请回归 | 使用已授权的测试账号覆盖企微直接添加、发送验证申请及接受请求。核对两端联系人状态 |
| 联系人详情 | 精确身份与同名确认、管理员私聊权限、账号及目标校验、字段缺失和关系未知、企微公开字段过滤、明确刷新后的回读和超时 | 在管理员私聊查普通联系人和企微联系人，与微信客户端显示的资料对照，验证单人刷新 |
| 音乐卡片与点歌 | 读取 `49/3` 与 `49/76`、合法链接发卡、唯一匹配、同名选择、曲库不可用、候选过期和跨会话拒绝、四种群聊触发模式、发送回执未知时按原键核对 | 私聊和已授权群聊验证一条已知歌曲链接与一次按歌名点歌。核对卡片显示与点击打开的平台。只有已验证可分享的音频流才验收微信内试听 |

开发时复用现有 pytest 和 Native HTTP/SSE mock，更新工具注册契约测试，执行现有好友、名片、历史、群聊唤醒和回执测试。完成后跑全量 pytest 和 Ruff。真实微信验收分别记录 Native 版本、操作类型和已核实的结果。通过兼容性验收后更新推荐部署版本及面向用户的功能说明。 [本地测试命令](development.md)
