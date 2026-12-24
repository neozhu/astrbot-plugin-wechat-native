# Agent WeChat v4.12.1 退出登录

要退出微信并保留本地历史，使用 `POST /v1/accounts/{a}/logout`。令牌需有 `login` 权限，请求头需带 `Idempotency-Key`（建议使用 ASCII，长度 1–200），无需请求体。HTTP 202 表示已受理。用返回的操作 ID 轮询 `GET /v1/accounts/{a}/account-operations/{id}`，核对账号和操作类型 `logout`。见 [OpenAPI](https://github.com/thisnick/agent-wechat/blob/v4.12.1/interfaces/http/openapi.json)。

同一账号下的 `POST /disconnect` 和 `POST /auth/disconnect` 只断开连接，保留登录信任。`POST /auth/logout-local` 只在当前守护进程退出，不向微信申请撤销登录。见 [OpenAPI 的 auth 路由](https://github.com/thisnick/agent-wechat/blob/v4.12.1/interfaces/http/openapi.json)。

守护进程[先持久化本地退出状态并禁止自动登录](https://github.com/thisnick/agent-wechat/blob/v4.12.1/packages/native-client-rust/crates/wechat-store/src/logout.rs)，再尝试远端退出。[退出操作实现](https://github.com/thisnick/agent-wechat/blob/v4.12.1/packages/native-client-rust/crates/wechat-core/src/logout.rs)保留历史和本地凭据，无法确认已撤销保存的设备授权。判断结果要同时看两个字段。

| `state` | `result.remoteOutcome` | 含义 |
| --- | --- | --- |
| `queued`、`submitting` | 可能变化 | 继续查询原操作 |
| `succeeded` | `confirmed` | 微信已接受退出 |
| `succeeded` | `not_attempted` | 本地已退出，未向微信提交 |
| `failed` | `failed` | 微信拒绝退出，本地仍禁止自动登录 |
| `needs_review` | `unknown` | 远端结果不明，保留原幂等键和操作 ID 供核查，避免换键重发 |
