# WeChat Native 联系人管理 · 代码评审与修复清单

2026-12-26 · [功能规格](SPEC-wechat-native-contact-management.md) · [交互原型](contact-preview.html) · [功能说明](features.md)

## 补充复核（2026-12-27）

- 联系人字段写入用当前视图签名去重。同一视图重复点击只提交一次，刷新后即使快照和版本与先前相同，也能重新发起已明确确认的修改。
- 单人资料同步回查原操作返回 404 时，清除过期 ID 并重新刷新。503 保留原 ID。此规则仅适用于资料刷新。
- 私聊备注和星标工具明确失败后，同一条消息可以重试相同参数。成功后继续去重，未决和部分成功的操作仍要核查原回执。
- 申请详情和接受后的「设置备注和标签」共用防连点和错误处理。头像仅缓存在当前账号的内存中，最多 200 张，超过 128 KiB 的图片数据 URL 只显示不缓存。切换账号或刷新列表会清空缓存，同步单人资料会更新对应头像。
- 本轮面板、好友、工具权限和 Chromium 定向回归共 170 项通过。另在临时空数据目录中运行[官方 Windows x64 版 Native v4.16.0](https://github.com/thisnick/agent-wechat/releases/tag/v4.16.0)，验证了发送和接受申请的 HTTP 请求体解析。未登录微信，未向真实联系人发起或接受申请。

### R12 企微申请权限

| 请求中的 `privacy` | 发送和接受接口的实测结果 |
| --- | --- |
| 省略整个对象 | 通过解析，测试账号不存在，返回 404 |
| 仅含 `hideTheirPosts: true` | 422，缺少 `chatsOnly` |
| 再补 `chatsOnly: false` | 422，缺少 `hideMyPosts` |
| 三个字段齐全，前两项为 false，`hideTheirPosts` 为 true | 通过解析，测试账号不存在，返回 404 |

[HTTP 类型定义](https://github.com/thisnick/agent-wechat/blob/v4.16.0/packages/native-client-rust/crates/wechat-api/src/contracts_contact_requests.rs#L53-L63)要求提供完整的三个布尔值。[企微校验](https://github.com/thisnick/agent-wechat/blob/v4.16.0/packages/native-client-rust/crates/wechat-core/src/contact_wecom.rs#L30-L41)要求 `chatsOnly` 和 `hideMyPosts` 均为 false。保留面板当前补齐字段的行为。

## 首轮修复复核（2026-12-27）

原清单 R1–R18 已处理。下文保留初评时的现象和行号，勾选表示代码与模拟环境的复核状态。真实微信账号尚未验收。

- **R1–R5** 已修复桌面与窄屏抽屉布局、版本冲突、失败回执和未决意图恢复。面板和私聊工具按账号核对同一目标，不同管理员不能绕过未决操作。重启后可按原操作 ID 或已核实的资源状态继续检查。标签名按原文核对，连续空格仅在展示时压缩。
- **R6–R12** 已覆盖中文输入法与选区、业务错误文案、搜索无结果、权限不完整、申请状态、游标隔离和旧版降级。可见头像按最多 3 张一组加载，组内共享身份核验，单张失败时继续显示其他头像。
- **R13–R18** 查看标签成员先按名称查询，再按 ID 匹配，计数限定为已加载范围。已补齐待处理角标、批量二次确认和失败项重试、接受后设置备注与标签、切换账号保留子页及焦点恢复。
- **验证** 最后一轮面板、工具、Native 与 Chromium 相关测试通过 520 项，另有操作、状态与面板统计测试通过 88 项。Ruff、Python 编译、JavaScript 语法和差异检查均通过。测试使用模拟 Native，未操作真实好友或申请。

## 初次评审结论与基线验证

**评审结论**　当前未提交代码的主体架构和职责边界符合 [AGENTS.md](../AGENTS.md)：[connection_view.py](../connection_view.py) 和 [main.py](../main.py) 仅负责路由、鉴权与声明，联系人业务收拢在 [contact_panel.py](../contact_panel.py) 和 [contact_actions.py](../contact_actions.py)，前端全部使用 DOM 节点与 `textContent`/`value` 规避 XSS，且严格落实了 Dashboard 管理员鉴权、账号 `scope` 校验、脱敏存储与企微群来源复核。

但当前存在 **5 项 P0 阻断级缺陷**（含 Chromium 实测复现的抽屉样式失效，以及多处会导致永久 `needs_review` 锁死或静默跳过提交的状态机问题）、**7 项 P1 重要缺陷与边界问题**、**6 项 P2 规格对齐与交互细节**，以及性能与自动化测试缺口。建议先完成 P0/P1 修复并补齐测试，再进入真实账号验收。

**当前基线验证**（在未提交工作区执行，代码行号对应本次评审时的快照）：

- `.venv/Scripts/python.exe -m ruff check .`：passed（0 错误）
- `.venv/Scripts/python.exe -m py_compile connection_view.py contact_actions.py contact_panel.py contact_details.py friend_requests.py main.py native_client.py own_profile.py`：passed
- `.venv/Scripts/python.exe -m pytest tests/test_connection_contacts.py tests/test_contact_actions.py tests/test_tool_contract.py tests/test_tool_policy.py -q`：99 passed
- `.venv/Scripts/python.exe -m pytest tests/test_connection_ui.py -k "contact or profile_icons or generated_signature" -q`：4 passed
- Chromium 计算样式实测（1280×800 与 320×640）：复现 `#contact-drawer` 特异性被覆盖（`padding: 0px`、`margin-left/right: 360px`、`display: grid`、高度被压到 `704px`）；确认 320×640 下联系人列表横向溢出为 0。

> 注：本次评审时环境未安装 `mattpocock-skills:code-review` 技能，且 `codebase-memory-mcp` 不可用，已按 [AGENTS.md](../AGENTS.md) 规则直接基于源码、测试与 Chromium 实测完成审查。

## 一、P0 阻断级修复（合入 / 真实验收前必须解决）

### R1 · P0　CSS 特异性冲突导致详情抽屉与弹窗样式整体失效（Chromium 已实测复现）

定位：[contacts.css](../views/connection/contacts.css#L29-L35)、[contacts.css](../views/connection/contacts.css#L73)、[index.html](../views/connection/index.html#L200-L201) vs [style.css](../views/connection/style.css#L1891)、[style.css](../views/connection/style.css#L1986-L1999)

**问题**　`#contact-drawer` 与 `#contact-editor` 位于 `#account-view` 内部。[style.css](../views/connection/style.css#L1891) 中的 `:is(.panel, #account-view, #groups-view, #attachments-view) dialog` 特异性为 `(1, 0, 1)`，`dialog[open]` 为 `(1, 1, 1)`，高于 [contacts.css](../views/connection/contacts.css#L29-L34) 中 `#contact-drawer` / `#contact-editor` 的 `(1, 0, 0)`。1280×800 实测 `#contact-drawer` 计算样式为 `padding: 0px`、`margin-left: 360px; margin-right: 360px`（居中弹窗而非右侧抽屉，且高度被限制为 `88vh` / 560px 宽）、`display: grid`（继承 `grid-template-rows: auto minmax(0, 1fr) auto`，第 2 个子元素空 `<p role="status">` 占满伸缩行）；窄屏 `@media(max-width:760px)` 的 `border-radius: 0; padding: 14px` 同样被覆盖。

**修复要求**　提高选择器特异性（如 `#account-view dialog#contact-drawer`、`#account-view dialog#contact-editor`，并在 `[open]` 上显式设置 `display: block`），确保桌面右贴边、全高、非零内边距与窄屏全屏样式生效；在 [test_connection_ui.py](../tests/test_connection_ui.py) 中增加几何位置与内边距断言。

- [x] 桌面端（1280×800）`#contact-drawer` 右侧贴边、全视口高、具备内边距且空状态行不再撑高。
- [x] 窄屏端（320×640 / ≤760px）`#contact-drawer` 全屏展示且无圆角与横向溢出。
- [x] `#contact-editor` 样式正常且不被 `style.css` 通用 `dialog[open]` 布局破坏。

### R2 · P0　`_SAFE_CODES` 过滤 `stale_contact_version`，HTTP 409 会把意图永久锁死在 `needs_review`

定位：[native_client.py](../native_client.py#L49-L160)、[native_client.py](../native_client.py#L230-L233)、[contact_panel.py](../contact_panel.py#L489-L497)、[contact_actions.py](../contact_actions.py#L191-L198)

**问题**　`NativeAPIError` 会把不在 `_SAFE_CODES` 中的错误码统一清洗为 `"request_failed"`，而 `"stale_contact_version"` 未加入 `_SAFE_CODES`。因此：

1. [contact_panel.py](../contact_panel.py#L492) 对 `error.code == "stale_contact_version"` 的判断永远不生效；又因 `409` 不在 `(400, 401, 403, 404, 405, 413, 422)` 中，版本冲突后会落入 `return UNKNOWN`，把 Plugin KV 永久锁死在无 `operation` 的 `needs_review` 状态。
2. [contact_actions.py](../contact_actions.py#L193) 同样未将 HTTP 409 版本冲突判为 `failed`，导致 SQLite `friend_operations` 永久卡在 `status='submitting', operation_id=NULL`。

**修复要求**　将 `stale_contact_version` 加入 `_SAFE_CODES`；在 [contact_panel.py](../contact_panel.py#L489-L497) 与 [contact_actions.py](../contact_actions.py#L191-L198) 中将 `stale_contact_version`（以及 `contact_panel.py` 中的 `contact_request_not_actionable`、`invalid_recipient_reference`）判定为明确拒绝并落盘为 `failed`。

- [x] `_SAFE_CODES` 保留 `stale_contact_version`。
- [x] 面板与工具遇到 `409 stale_contact_version` 均标记 `failed`，刷新版本后可继续修改。
- [x] 面板遇到 `contact_request_not_actionable`、`invalid_recipient_reference` 均标记 `failed` 并提示原因。

### R3 · P0　确定失败与超时待核对状态机缺陷导致联系人编辑永久卡死

定位：[contact_actions.py](../contact_actions.py#L163-L206)、[contact_panel.py](../contact_panel.py#L326-L338)、[contact_panel.py](../contact_panel.py#L446-L468)（参考 [group_panel.py](../group_panel.py#L699-L767)）

**问题**　存在三处状态机隐患：

1. **远程确定失败未落盘为 `failed`**（[contact_actions.py](../contact_actions.py#L199-L206)）：轮询结果若为 `state == "failed"` 且 `remoteOutcome in ("not_attempted", "rejected")`，代码未更新状态为 `"failed"`，而是继续保持 `needs_review`，导致后续无法再修改该联系人的该字段。
2. **已有 `operation_id` 但 `signature`/`desired` 变化时未先回查**（[contact_panel.py](../contact_panel.py#L451)、[contact_actions.py](../contact_actions.py#L170)）：一旦写入轮询超时进入 `needs_review`（已记录 `operation_id`），之后只要联系人 `revision` 变动或用户改填新值，代码在回查 `writer.operation(operation_id)` **之前**就直接返回 `UNKNOWN` / `needs_review`，导致永远无法核销。
3. **`matches(row, changes)` 在检查 `pending` 之前执行**（[contact_actions.py](../contact_actions.py#L163-L166)、[contact_panel.py](../contact_panel.py#L326-L327)）：若先前有修改为 `"B"` 处于 `needs_review`（本地快照仍为 `"A"`），此时再次提交 `"A"` 会直接返回 `confirmed`/`success`，掩盖在途未决变更；反之若 `"B"` 已同步，提交 `"B"` 也会提前返回而不清理 KV 中旧的 `needs_review`。

**修复要求**　在 `contact_actions.py` 补齐 `state == "failed"` 且 `remoteOutcome in ("not_attempted", "rejected")` 时更新为 `failed`；存在待核对记录且已拿到 `operation_id` 时，先回查原 `operation` 再决定核销放行或提示刷新（参考 [group_panel.py](../group_panel.py#L699-L767)）；将 `pending` 检查移到 `matches(row, changes)` 之前。

- [x] 轮询返回远程确定失败后标记为 `failed`，后续新请求可正常提交。
- [x] 轮询超时留下 `operation_id` 后，即使 `revision` 或新输入变化，也能先回查原操作并按结果核销。
- [x] 存在在途 `needs_review` 时提交原值不再误返 `confirmed`/`success`；状态已吻合目标值时能正确清理旧意图。

### R4 · P0　`wechat_update_contact_labels` 与 `wechat_set_contact_labels` 意图持久化割裂，可绕过 `needs_review` 保护

定位：[contact_actions.py](../contact_actions.py#L141-L153) vs [wechat_actions.py](../wechat_actions.py#L533-L553)

**问题**　两个工具都操作同一资源 `PATCH /contacts/{id}` 的 `labelIds` 并共享 `label_set_lock`，但 `wechat_set_contact_labels` 记在 `action_intents`（`action='set_labels'`，启动时由 `WeChatActions.recover()` 恢复），而 `wechat_update_contact_labels` 记在 `friend_operations`（`action='contact_labelIds'`），两者互不检查对方表中的未决意图。一次不确定的全量设置后，模型立刻调用增量更新（或反之）会直接发起新提交，违反 [AGENTS.md](../AGENTS.md)“保留 `needs_review` 而非创建新提交”的要求。

**修复要求**　让 `wechat_update_contact_labels` 在读取当前标签并计算出目标集合后直接复用 `WeChatActions.set_contact_labels` 的意图链（或统一两者的持久化表与待核查交叉检查）。

- [x] 任一工具产生 `labelIds` 的 `needs_review` 后，调用另一工具不会绕过保护发起新提交。
- [x] 启动恢复逻辑能够覆盖未决的标签增减意图。

### R5 · P0　KV 签名缺少视图 nonce 导致合法重复操作被静默跳过，且无幂等键操作 503 后无法核销

定位：[contact_panel.py](../contact_panel.py#L299-L310)、[contact_panel.py](../contact_panel.py#L371-L383)、[contact_panel.py](../contact_panel.py#L446-L447)（参考 [group_panel.py](../group_panel.py#L424-L427)）

**问题**　存在两类问题：

1. **合法重复操作被吞掉**：复现路径——空标签列表下新建 `"VIP"` → KV 记录 `key=contacts:digest([scope, "create_label", hash("VIP")])`、`signature=digest([digest([]), ...])`、`status="accepted"` → 删除 `"VIP"`（标签列表恢复为空，`revision` 再次等于 `digest([])`）→ 再次新建 `"VIP"` → 命中 [contact_panel.py](../contact_panel.py#L446-L447) `previous.get("status") == "accepted" and previous.get("signature") == signature`，直接返回 `{"status": "accepted"}`，**完全不调用 Native**，界面提示已受理但刷新后标签不存在。类似风险也存在于 `send_request`（好友申请过期后用相同验证语重新发起）和 `delete_contact`（删后重加再删且快照字段相同）。
2. **无幂等键操作 503 后无法核销**：对无幂等键且 `observed=None` 的操作（标签增删改、删除好友、删除申请），一旦提交时返回 503 未拿到 `operation_id`，KV 中无从按幂等键回查，会永久停留在 `needs_review`。

**修复要求**　参考 [group_panel.py](../group_panel.py#L424-L427) 在 `revision` / 句柄中携带单次视图 nonce，仅对同一视图内的双击/重放去重，不误伤后续新的用户意图；为无幂等键且 `observed=None` 的操作补齐通过刷新列表/详情回读状态以核销 `needs_review` 的路径。

- [x] 标签“新建 → 删除 → 同名新建”实际向 Native 提交两次创建请求。
- [x] 同理验证 `send_request`（重新搜索新句柄）与 `delete_contact`（重新拉取新详情）不会被旧 `accepted` 吞掉。
- [x] 无幂等键操作遇 503 丢失回执后，可通过回读状态核销并恢复后续操作。

## 二、P1 重要缺陷与边界问题

### R6 · P1　搜索结果返回时重建搜索框 DOM，打断中文输入法（IME）与选区

定位：[contacts.js](../views/connection/contacts.js#L225-L240)

**问题**　`load()` 在 `!cursor` 时调用 `directory()` 执行 `pane.replaceChildren(...)`，直接销毁并重建 `<input type="search">`。在中文输入法拼写期间结果返回会打断组词，且 `setSelectionRange(caret, caret)` 会折叠用户的文本选区。

**修复要求**　保持搜索工具栏常驻，仅更新 `list`、`counter`、`more` 以及分类下拉选项。

- [x] 输入法组合输入及文本选区在异步搜索返回时不被打断或重置。

### R7 · P1　后端 4xx `LoginError` 文案在前端被吞成泛化错误

定位：[contact_panel.py](../contact_panel.py#L51-L60)、[contact_panel.py](../contact_panel.py#L168-L169)、[contacts.js](../views/connection/contacts.js#L88)（参考 [own_profile.py](../own_profile.py#L178-L199)）

**问题**　[contact_panel.py](../contact_panel.py#L168-L169) 对标签重名、非法分隔符、版本冲突等常见业务错误抛出 `LoginError(..., 400/409)`。在真实 AstrBot `PluginView` 桥接中非 2xx 会 reject Promise，而 [contacts.js](../views/connection/contacts.js#L88) 的 `catch` 调用无参 `error()`，用户只能看到“请求未完成，请核对账号、权限和连接”，看不到真实错误原因。

**修复要求**　参照 [own_profile.py](../own_profile.py#L178-L199) 对业务校验/冲突返回带 `reason` 的 200（或由前端解析错误响应），并补齐标签名规则的前端校验提示。

- [x] 标签重名、非法分隔符、版本冲突等常见错误在面板上展示准确可读的中文提示。

### R8 · P1　搜索添加好友未处理「未找到用户」场景

定位：[contact_panel.py](../contact_panel.py#L229-L237)（参考 [friend_requests.py](../friend_requests.py#L375-L383)）

**问题**　`action == "search"` 未像 [friend_requests.py](../friend_requests.py#L375-L383) 那样捕获 `404`、`contact_discovery_rejected`、`wecom_context_required`；且当 `displayName` 为空时 `verify(isinstance(name, str))` 会抛 409（“账号或资料已变化”）。

**修复要求**　复用或对齐 `friend_requests.py` 的错误处理，对未找到用户返回明确的业务结果而非 409 或泛化失败。

- [x] 搜索不存在的微信号、被拒绝发现或缺少企微群来源时，返回准确提示而非“账号或资料已变化”。

### R9 · P1　`contact()` 返回未清洗的原始标签名

定位：[contact_panel.py](../contact_panel.py#L80) vs [contact_panel.py](../contact_panel.py#L536)

**问题**　`[dict(id=t["id"], name=t["name"]) for t in labels if _safe_label(t)]` 丢弃了 `_safe_label(t)` 返回的清洗/截断结果，直接写入了原始 `t["name"]`。

**修复要求**　改为复用 `_safe_label(t)` 的返回值（与 [contact_panel.py](../contact_panel.py#L536) 的 `labels()` 一致）。

- [x] 联系人列表与详情中的标签名均经过 `_safe_label` 清洗与长度限制。

### R10 · P1　部分 `privacy` 缺失时仍显示必报错的「朋友权限」按钮

定位：[contacts.js](../views/connection/contacts.js#L385-L393)、[contact_actions.py](../contact_actions.py#L45-L48)

**问题**　只要 `p.privacy` 为真值（例如 `{}` 或仅包含 1~2 个布尔字段），抽屉就会渲染“朋友权限”按钮。点击后会出现空表单，或提交时被 [contact_actions.py](../contact_actions.py#L45-L48) 拒绝。

**修复要求**　前端仅在 `Object.keys(flags).every(k => typeof p.privacy[k] === "boolean")` 时开放编辑按钮。

- [x] `privacy` 字段不完整时不展示可点击的“朋友权限”按钮，避免把未知权限显示成关闭或提交失败。

### R11 · P1　AI 工具申请查询缺失 `isContact` 且返回 `action` 名与旧版适配不统一

定位：[friend_requests.py](../friend_requests.py#L575)、[friend_requests.py](../friend_requests.py#L999-L1005)、[contact_actions.py](../contact_actions.py#L38-L40)、[contact_actions.py](../contact_actions.py#L148)、[main.py](../main.py#L618-L619)

**问题**　存在以下不一致与缺漏：

1. `wechat_get_friend_request` 以及 `wechat_list_friend_requests(direction="outgoing")` 均未返回 `isContact`，模型无法区分已发送/非待处理记录是“已确认好友”还是“等待接受/已失效”。
2. [contact_actions.py](../contact_actions.py#L148) 返回 `action="contact_remark"` / `"contact_labelIds"`，而错误路径走 `run_friend` 返回 `"remark"` / `"add_labels"`，[main.py](../main.py#L618-L619) 提前拦截返回 `"update_contact_labels"`（且校验早于权限检查）。
3. `contact_actions.py` 缺少 `partial` 回执处理、缺少 `native_version` / 旧版 `Idempotency-Key` 适配；[contact_actions.py](../contact_actions.py#L39) 在 `starred` 字段缺失时抛 `invalid_request` 而非 `not_available`。

**修复要求**　补齐申请查询中的 `isContact`；统一各工具成功/错误路径的 `action` 字段并把参数校验置于权限检查之后（或复用 `run_friend`）；补齐 `partial` 与旧版适配，并将 `starred` 缺失调整为 `not_available`。

- [x] `wechat_get_friend_request` 与 `outgoing` 列表明确返回 `isContact`。
- [x] 新工具正常与异常返回的 `action` 名保持一致，未授权调用优先返回 `permission_denied`。
- [x] `contact_actions.py` 正确处理 `partial` 回执、旧版适配及缺失 `starred` 字段。

### R12 · P1　分页游标绑定、版本降级提示、企微隐私字段、关闭态校验与参数隔离

定位：[contact_panel.py](../contact_panel.py#L172)、[contact_panel.py](../contact_panel.py#L206-L277)、[contact_panel.py](../contact_panel.py#L346-L348)、[native_client.py](../native_client.py#L1141-L1153)、[connection_view.py](../connection_view.py#L89-L90)

**问题**：

1. [contact_panel.py](../contact_panel.py#L206-L277)：`list` 与 `requests` 的分页 `cursor` 未像 [group_panel.py](../group_panel.py#L673-L695) 那样绑定 `(scope, action, search, relation/direction)`，且 `page["items"]` / `data["items"]` 缺少 `isinstance(..., list)` 校验。
2. [contact_panel.py](../contact_panel.py#L172)：未针对 `404`/`405` 提示“当前 Native 版本不支持此操作”，也未捕获 `MediaError`（头像校验失败会落入兜底异常处理）。
3. [contact_panel.py](../contact_panel.py#L346-L348)：企微发/收申请传 `{"hideTheirPosts": true}` 时会被补齐为含 `chatsOnly: false, hideMyPosts: false` 的完整对象，需核对 Native v4.16 契约是否接受企微请求携带这两个键。
4. [native_client.py](../native_client.py#L1141-L1153)：`if self.closed: raise NativeAPIError(0)` 留在 `profile_image` 中而未下沉到 `_account_image`，导致 `contact_avatar` 缺少已关闭客户端检查。
5. [connection_view.py](../connection_view.py#L89-L90)：直接改写请求字典 `values["actor"] = request.username`，建议作为独立参数传入 `panel.handle(bot, values, actor=request.username)`，避免客户端参数和服务端身份混在同一字典。

**修复要求**　按以上 5 点逐项补齐校验与参数隔离，并核对 Native v4.16 企微申请的 `privacy` 请求体契约。

- [x] `list` 与 `requests` 分页游标绑定筛选上下文并校验 `items` 为列表。
- [x] `404`/`405` 返回明确版本/资源提示，捕获 `MediaError` 并返回安全文案。
- [x] 核实并按 Native v4.16 契约传递企微申请的 `privacy` 对象。
- [x] `_account_image` 统一检查 `self.closed`；`actor` 通过独立参数传入 `panel.handle`。

## 三、P2 与规格文档的功能差距与交互细节（需补齐或确认更新规格）

### R13 · P2　标签「查看成员」与分类筛选仅覆盖第 1 页

定位：[contacts.js](../views/connection/contacts.js#L217)、[contacts.js](../views/connection/contacts.js#L294)、[contacts.js](../views/connection/contacts.js#L456) · 对应规格：[P0 查找和整理好友](SPEC-wechat-native-contact-management.md)

**问题**　点击标签「查看成员」只加载 `search=""` 的前 30 位好友再前端按 ID 过滤；好友超过 30 人时容易显示 0 匹配。此外若 `api("labels")` 请求失败，下拉框缺少对应标签选项会导致显示值与 `filter` 状态不一致。

- [x] 点击「查看成员」按标签名传给 Native 作为搜索候选（或明确标注当前仅筛选已加载范围），再按标签 ID 精确核对。
- [x] 标签列表加载失败时分类筛选 UI 与内部状态保持一致。

### R14 · P2　「好友申请」子 Tab 角标不会主动加载且切到「已发送」可能被清空

定位：[contacts.js](../views/connection/contacts.js#L537) · 对应规格：[页面结构与响应式规则](SPEC-wechat-native-contact-management.md)

**问题**　角标仅在点进「好友申请」Tab 渲染时更新；且切换到「已发送」时若响应不含 `pendingIncomingCount`，会把已有角标隐藏。

- [x] 绑定账号后按需轻查一次待处理申请数（未知时保持隐藏）。
- [x] 仅在 `typeof data.pending === "number"` 时更新角标，切到「已发送」不误清角标。

### R15 · P2　批量增减标签缺少提交前确认、失败项重试及进度框关闭刷新

定位：[contacts.js](../views/connection/contacts.js#L421-L443) · 对应规格：[P1 高级管理](SPEC-wechat-native-contact-management.md)

**问题**　勾选标签点击“保存”后直接提交，缺少目标与变更二次确认；未区分明确失败与 `needs_review`，无“重试已确认失败项”入口；中途关闭进度框会跳过 `await load()` 导致页面保留旧 `revision`；完成后调用 `load()` 会丢弃已翻页的后续列表。

- [x] 提交前展示目标人数和增减标签确认摘要。
- [x] 区分成功、明确失败、待核对结果，支持仅对已确认失败项重试（禁止整批重发）。
- [x] 进度框关闭或完成后正确刷新相关条目，避免保留过期 `revision`。

### R16 · P2　接受好友申请后直接设置备注和标签

定位：[SPEC-wechat-native-contact-management.md](SPEC-wechat-native-contact-management.md)、[features.md](../docs/features.md#L78)、[contacts.js](../views/connection/contacts.js#L160-L163)

**问题**　规格 P0 要求“支持接受后单独设置备注和标签，等待好友关系同步后再写，后续失败不得重复接受”。当前实现与 [features.md](features.md#L78) 仅以 toast 提示用户手动前往「联系人」Tab 设置。

- [x] 二选一确认：在面板补齐接受后的备注/标签引导与待同步写入流程，或同步修订规格文档将此项调至后续迭代。

### R17 · P2　切换账号未保留当前子 Tab 导航意图

定位：[contacts.js](../views/connection/contacts.js#L123-L147) · 对应规格：[页面结构与响应式规则](SPEC-wechat-native-contact-management.md)

**问题**　规格要求“切换账号清空所有联系人状态，保留当前子 Tab 的导航意图”。当前 `bind()` 调用 `reset()` → `show("profile")`，切换账号后总是强制回到「个人资料」。

- [x] 切换已登录账号时清空联系人列表、引用、草稿和抽屉，但保留当前子 Tab 导航位置。

### R18 · P2　前端交互与可访问性细节

定位：[contacts.css](../views/connection/contacts.css#L9)、[contacts.js](../views/connection/contacts.js#L136)、[contacts.js](../views/connection/contacts.js#L378)、[contacts.js](../views/connection/contacts.js#L448)、[contacts.js](../views/connection/contacts.js#L540-L558)

- [x] 移除 [contacts.css](../views/connection/contacts.css#L9) `#profile-content .profile-bio` 上的 `pointer-events: none`，恢复头部昵称/微信号/签名的文本选择。
- [x] 切换好友申请方向加载期间禁用旧列表点击，翻页按 `requestId` 去重（[contacts.js](../views/connection/contacts.js#L540-L558)）。
- [x] 抽屉内“设为星标”按钮接入 `writing` 互斥保护，避免与“修改备注”等并发触发 409（[contacts.js](../views/connection/contacts.js#L378)）。
- [x] 详情内编辑导致当前联系人离开筛选列表时，关闭抽屉将焦点回退到有效锚点（如搜索框或列表容器），避免丢失到 `body`（[contacts.js](../views/connection/contacts.js#L136)）。
- [x] 在标签新建/重命名对话框补充 Native 规则校验提示（最大 36 计量单位、表情计 2、禁空白/重复/分隔符 `、，；,;`）（[contacts.js](../views/connection/contacts.js#L448)）。

## 四、性能观察与自动化测试补齐清单

### 性能观察

- **头像请求放大**（[contact_panel.py](../contact_panel.py#L146-L154)）：每加载 1 个联系人头像都新建 `NativeClient` 并额外请求 `/status` + `/accounts/{id}`，一页 30 人即产生 90 次本地 HTTP 请求。虽然前端限制了 3 并发与懒加载，后续可考虑轻量复用或短期缓存身份探测结果。

### 自动化测试补齐（对照规格验收条件 1–5）

- [x] [tests/test_connection_contacts.py](../tests/test_connection_contacts.py)：补充 `stale_contact_version` 409、`state="failed"` 远程拒绝后恢复可写、`partial` 回执、标签“新建 → 删除 → 同名新建”、无幂等键操作 503 回读核销、`labelsTruncated` 禁用写入、分页游标跨条件拒绝以及 Native < v4.16.0 降级用例。
- [x] [tests/test_contact_actions.py](../tests/test_contact_actions.py)：补充 `stale_contact_version` 409、远程 `failed` 落盘、`wechat_set_contact_labels` 与 `wechat_update_contact_labels` 交叉 `needs_review`、`starred` 缺失返回 `not_available` 以及新工具 `action` 名一致性用例。
- [x] [tests/test_connection_ui.py](../tests/test_connection_ui.py)：补充抽屉桌面右贴边/内边距与窄屏全屏几何断言、320px 窄屏无横向溢出及返回恢复滚动/焦点、深色主题与超长昵称/标签、个人资料「常用位置」从空列表添加/编辑/取消删除/确认删除并切换子 Tab 返回核对的回归用例。
