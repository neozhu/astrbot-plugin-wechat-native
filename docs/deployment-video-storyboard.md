# WeChat Native 同机 Docker 部署视频 · 分镜脚本与架构蓝本

2026-12-27 · [部署文档](deployment.md) · [现有部署图](wechat-native-deployment.png) · [产品样式基准](../views/connection/style.css) · [插件标识](../logo.png)

> 中文配音版。按 60 fps 标注，帧段左闭右开，秒数取两位小数。画面为部署流程演示，微信扫码由用户完成。

[GitHub 源码](https://github.com/neozhu/astrbot-plugin-wechat-native) · [部署文档](https://github.com/neozhu/astrbot-plugin-wechat-native/blob/main/docs/deployment.md) · 仓库首页选择 **Code → Download ZIP** 可下载源码和文档。

---

## 一、项目 Brief 与成片规格

| 项目 | 设定 |
| --- | --- |
| 产品与功能 | **AstrBot × WeChat Native**：在同一台 Linux 主机上用 Docker Compose 安全部署 `astrbot` 与 `agent-wechat-native`，并通过 Codex / AI IDE 一句提示自动完成部署 |
| 目标受众 | 想把个人微信接入 AstrBot 的自托管开发者、运维与普通插件用户 |
| 核心承诺 | 不用逐条手动敲权限和 YAML，把 `docs/deployment.md` 和一段提示交给 Codex / AI IDE，就能完成双容器安全部署与上线验证 |
| 输入 → 输出 | 输入：`docs/deployment.md` + 一段自然语言提示 → 输出：运行中的双容器（`host` 网络 + `127.0.0.1:6174` + 双 Token 权限隔离）与面板「已连接 · 在线」 |
| 成片规格 | **69.50 秒**（**4170 帧 @ 60fps**），**1920 × 1080（16:9）**，H.264 Rec.709，响度 `-15 ~ -14 LUFS`（峰值 `< -1 dBTP`） |
| 形式定位 | Launch / Short Explainer（短教程演示片，静音下也可完全看懂） |
| 视觉世界 | **Block Grid**（系统基础设施风），色板直接继承插件面板 [style.css](../views/connection/style.css)：浅底 `#F8FAFC`、卡片 `#FFFFFF`、边框 `#E2E8F0`、主文字 `#0F172A`、次文字 `#475569`、深色场（仅终端 / AI IDE / 架构高潮幕）`#0B1120`；唯一主强调蓝 `#2563EB`（深场 `#60A5FA`），微信在线语义绿 `#10B981` |
| 字体与禁区 | 全片无衬线字体（中文 `PingFang SC` / `Microsoft YaHei UI`，西文 `Geist` / `Inter`，字重 `400–550`）；配置和终端也用无衬线字体；禁用紫色渐变、霓虹光晕、AI 星星图标、手写体、屏幕震动/闪白与装饰性卡片 |
| 品牌素材 | 使用仓库内真实的微信绿色气泡标识 [logo.png](../logo.png)、面板真实配色与组件结构；Codex / Docker / Nginx 等外部标识在制作阶段按真实全彩 mark 或忠实界面重构 |

---

## 二、核心架构图（片中动画蓝本）

### 图 1：同机 Docker 部署架构图（对应 B6、B9 海报帧）

完整还原 [deployment.md](deployment.md) 的网络、权限与数据卷边界，片中会以等距/平面节点逐层生长，并让信号沿 `127.0.0.1:6174` 流动点亮。

```mermaid
flowchart LR
    Admin["管理端浏览器<br/>(仅开放管理网络)"] -->|"HTTP :6185"| AstrBot

    subgraph Host["Linux 宿主机 (Docker Compose · network_mode: host)"]
        direction LR
        subgraph C1["AstrBot 容器 (soulter/astrbot:latest)"]
            AstrBot["AstrBot + WeChat Native 插件<br/>(进程内适配器)"]
        end
        subgraph C2["agent-wechat-native 容器"]
            Native["Native HTTP/SSE 服务<br/>(user 10001:10001 · read_only · cap_drop: ALL)"]
        end
        V1[("astrbot_data<br/>(配置 · 会话 · 附件库 · 回执)")]
        V2[("agent_wechat_native_data<br/>(账号 · 登录态)")]
        V3[("agent_wechat_native_scratch<br/>(临时快照空间)")]
        T1["api-token (600 · 只读挂载)"]
        T2["admin-token (600 · 仅挂载 AstrBot)"]
        Cfg["server.toml (644 · 监听 127.0.0.1:6174)"]

        AstrBot <-->|"HTTP / SSE · http://127.0.0.1:6174"| Native
        AstrBot --- V1
        Native --- V2
        Native --- V3
        T1 -.-> AstrBot
        T1 -.-> Native
        T2 -.-> AstrBot
        Cfg -.-> Native
    end

    Native <-->|"微信协议"| WeChat["微信服务"]
```

> 安全要点（对应片尾收口）：不配置 `ports`，Native `6174` 仅监听本机回环；`admin-token` 由 Native CLI 签发且**只读挂载到 AstrBot**（不回显明文）；跨主机场景可在 Native 前置 Nginx HTTPS（`8443`）与私有 CA（`ca_cert`）。

### 图 2：AI 托管部署工作流（对应 B3–B8、B10）

```mermaid
flowchart LR
    In["开发者输入<br/>(docs/deployment.md + 一段提示)"] --> AI["Codex / AI IDE<br/>(读取文档并按步骤执行)"]
    AI --> S1["1. 生成配置与占位文件<br/>(server.toml + 双 600 Token)"]
    S1 --> S2["2. 写入 compose.yaml<br/>(host 网络 · 只读安全加固)"]
    S2 --> S3["3. 启动与扫码登录<br/>(docker compose up -d · wx auth login)"]
    S3 --> S4["4. 签发独立 admin-token<br/>(JSON 仅落盘不回显)"]
    S4 --> S5["5. 绑定表单与连通验证<br/>(WeChat Native 面板: 已连接 · 在线)"]
```

### 图 3：69.50 秒叙事节奏与四幕结构

```mermaid
flowchart LR
    A1["第 1 幕 · 插件用途与下载<br/>(0.00–11.33s · B1–B2)<br/>浅底 · 微信翻译示例与源码入口"] --> A2["第 2 幕 · AI 接管转折<br/>(11.33–18.27s · B3–B4)<br/>深底 · 交给 Codex / AI IDE"]
    A2 --> A3["第 3 幕 · 自动执行 4 步<br/>(18.27–31.78s · B5–B8)<br/>深浅切换 · 配置/拓扑/扫码/Token"]
    A3 --> A4["第 4 幕 · 高潮与落版<br/>(31.78–69.50s · B9–B12)<br/>架构全景亮灯 → 参数与四个标签 → 落版"]
```

---

## 三、故事结构、概念选择与母题（Cinetic 规范）

### 故事五要素（`BEATS.md` 首块）

1. **主角（Who）**：想把个人微信接入 AstrBot 的开发者。
2. **渴望与代价（Want & Cost）**：想在自己的 Linux 主机上安全跑通双容器；但手动部署要记 `server.toml`、`10001:10001`、`chmod 600`、`network_mode: host`、`admin-token` JSON 落盘和容器内路径映射，越滚越长容易出错。
3. **转折（Turn，约 16%）**：切入 **Codex / AI IDE** 工作区，把 `docs/deployment.md` 拉入上下文，只打一句提示，AI 接管整个部署流程。
4. **连贯动作（Steps）**：AI 基于同一份 `wechat-bot` 工程依次完成 4 个因果步骤——写 `server.toml` 与权限 `600` 的双 Token → 写加固后的 `compose.yaml` 并构建双容器拓扑 → `docker compose up -d` 并引导手机扫码确认 → 签发不回显明文的 `admin-token` → 填入容器内路径验证面板在线。
5. **回报（Payoff）**：全景架构图沿 `127.0.0.1:6174` 瞬间点亮，讲解「已连接 · 微信在线」的成功判据和四个管理页，最后核对三条安全边界。

### 概念选择

- `Concept: Before & After（前后反差）+ Map & Dive（架构俯瞰与下钻）`，因为部署教程同时包含「手动繁琐 vs AI 托管」的强烈效率反差，以及双容器网络/挂载关系的系统空间表达。
- **淘汰候选**：
  - *纯终端录屏（One task start to finish）*：难以直观展现 `host` 网络、只读挂载与双 Token 隔离边界。
  - *纯文字卡片轮播（The case）*：缺乏真实产品界面与系统架构质感，违反 Cinetic “让结果发生于真实界面”的原则。

### 标志性视觉母题（Signature Motif）

- **沿 `127.0.0.1:6174` 轨道流动的蓝色信号点（`#2563EB`）**：
  - 开场用蓝色 AI 头像标明回复方；
  - 穿过 Codex 提示输入框变成部署任务节点；
  - 在 B6–B9 沿着宿主机拓扑连线流动并点亮双容器与数据卷；
  - 在 B10 依次标记服务地址、账号和面板标签；
  - 在 B12 落版时以圆形遮罩露出微信标志和网站。

### 纯文案通读校验（Play the words alone）

全片用短句概括每拍要点，下列为叙事提纲，实际口播见逐拍表（1080p 下字号约 `52–68px`，字重 `450–520`）：

1. 微信 AI 回复示例与 GitHub 下载入口（B1–B2）
2. 最省事的部署，交给 Codex / AI IDE（B3）
3. 一段提示，让 AI 自动完成部署（B4，核心金句）
4. 先准备配置与 600 权限凭据（B5）
5. 双容器 host 网络，本机直连 6174（B6）
6. 启动容器，扫码登录微信（B7）
7. 独立签发管理 Token，不回显明文（B8）
8. 整套部署，一次点亮（B9，海报帧/高潮）
9. 核对机器人设置，浏览面板四个标签（B10a–f）
10. 安全边界清晰，数据卷持久保留（B11）
11. AstrBot × WeChat Native（B12 落版）
    - 部署有问题欢迎联系咨询 · blazorserver.com

### 片中展示的 Codex / AI IDE 提示词原文（可真实复制使用）

```text
请按 docs/deployment.md 在当前 Linux 主机完成同机 Docker 部署，Native 镜像使用 v4.16.0，保留已有凭据：
1. 生成 /opt/agent-wechat-native/server.toml 和 api-token（10001:10001, 600）及 admin-token 占位文件；
2. 编写 host 网络、只读加固的 compose.yaml 并启动容器；
3. 登记 local 服务，引导我创建账号并扫码登录微信；
4. 用 Native CLI 签发独立 admin-token（不要在终端回显明文），重建 astrbot 挂载检查；
5. 最后告诉我 AstrBot 表单应填写的容器内路径与连接验证结果。
```

> 画面处理：提示词输入框展示核心首句并快速滚动到完整 5 条，保持打字速度自然（不整段瞬爆），其余部分在 B4 的卡片中以清晰可读的排版呈现。

---

## 四、逐拍分镜表（69.50s · 4170 帧 @ 60fps）

> 相邻两拍均使用不同构图标签（Composition Tag）；全片第 0 帧即处于运动中，无静态片头、无淡入黑场、无片尾音效。

| 拍号 | 时间 / 帧段 | 中文口播 | 构图标签 | 视觉画面与动效细节 | 屏幕文案 / 关键元素 | 衔接下一拍（Join） | 声音设计 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **B1** | 0.00–5.87s<br/>`0–352` | WeChat Native 是 AstrBot 的微信插件，能让 AI 在个人微信里回复消息。 | `chat-demo` | 一问一答演示微信翻译，介绍 AstrBot 微信插件 | 让 AI 在个人微信里回复消息 | 展开 GitHub 仓库与文档二维码 | 配乐 |
| **B2** | 5.87–11.33s<br/>`352–680` | 扫描二维码，打开 GitHub 仓库。部署文档就在 docs 目录里。 | `source` | 二维码直达部署文档，显示仓库地址和源码下载入口 | github.com/neozhu/astrbot-plugin-wechat-native · Code → Download ZIP · docs/deployment.md | 同名文件进入 IDE | 配乐 |
| **B3** | 11.33–15.15s<br/>`680–909` | 把部署文档交给 Codex，或你的 AI 开发工具。 | `workspace-reveal` | 指针从文件树移动到输入框，文档作为上下文附件落位 | 把部署文档交给 Codex / AI IDE | 同一输入框放大，文件树移出 | 鼠标轻击 |
| **B4** | 15.15–18.27s<br/>`909–1096` | 只用一段提示，就能让它按文档部署。 | `prompt-macro` | 逐字输入首句，展开五项任务摘要，发送按钮下压并变为勾选 | 一段提示，完成同机部署 | 蓝色进度线展开，切至文件 | 键盘与回车 |
| **B5** | 18.27–21.82s<br/>`1096–1309` | 第一步，写好配置，限制凭据文件的权限。 | `file-cards` | 依次展示 server.toml、api-token 和 admin-token 占位，核验 644、600、600 | 先写配置，再限制凭据权限 | 宿主机底板由倾斜转平 | 配乐 |
| **B6** | 21.82–24.73s<br/>`1309–1484` | 第二步，两个容器都用宿主机网络。 | `iso-architecture` | 双容器与回环连线逐层就位，显示三个卷和完整 Native 镜像名 | 两个容器，共用宿主机网络 · v4.16.0 | 进入深色执行摘要 | 配乐 |
| **B7** | 24.73–28.15s<br/>`1484–1689` | 第三步，启动服务，用手机扫码确认。 | `terminal-flow` | 依次展示 Compose 校验、启动、登记服务、创建账号、登录。示意码扫过后显示本人确认 | 启动容器，用手机扫码确认 | 账号 me 进入签发链路 | 配乐 |
| **B8** | 28.15–31.78s<br/>`1689–1907` | 第四步，单独签发管理令牌，明文不回显。 | `security-pipe` | 账号经脱敏闸门连接 admin-token，显示文件路径、600 与只读挂载对象 | 独立签发管理令牌，明文不回显 | 从文件位置圆形展开全景 | 末段留出 0.6 秒呼吸 |
| **B9** | 31.78–36.15s<br/>`1907–2169` | 看，两套服务在同一台主机上，通过回环地址直连。 | `full-map-spectacle` | **全片高潮 / Spectacle + Poster Frame（推荐海报帧：`35.45s / 2127 帧`）**：完整呈现图 1 同机 Docker 部署架构图；浏览器 `:6185` → `AstrBot` ↔ `127.0.0.1:6174 (HTTP/SSE)` ↔ `agent-wechat-native` ↔ `微信服务` 四段链路按因果依次亮起蓝色信号点，下方三枚数据卷与两枚 Token 挂载虚线稳稳发光 | `微信接入 AstrBot 的完整链路` | 从管理端圆形展开表单 | 音乐主高潮（Lift）准确落在第 `1907` 帧！ |
| **B10a** | 36.15–41.20s<br/>`2169–2472` | 打开机器人设置，填入服务地址和 Native 返回的账号编号。 | `settings` | 机器人接入设置实机裁图，账号值用示例代替 | http://127.0.0.1:6174 · Native Account ID 来自 /v1/accounts | 切至凭据路径 | 配乐 |
| **B10b** | 41.20–44.88s<br/>`2472–2693` | 令牌留空，填好两份凭据在容器里的路径。 | `secrets` | 放大同机挂载路径，提示连接成功的判据 | token_file 与 admin_token_file 分别指向 /run/secrets/wechat-api-token 与 /run/secrets/wechat-admin-token | 进入面板 | 配乐 |
| **B10c** | 44.88–48.50s<br/>`2693–2910` | 数据概览，查看消息趋势和模型用量。 | `overview` | 实机汇总卡片与七日趋势图 | 数据概览 | 切换账号管理 | 鼠标轻击 |
| **B10d** | 48.50–51.73s<br/>`2910–3104` | 账号管理，可以添加账号，扫码登录。 | `account` | 展示添加账号与重新登录入口，账号脱敏 | 账号管理 | 切换群聊管理 | 配乐 |
| **B10e** | 51.73–56.27s<br/>`3104–3376` | 微信在线后，在群聊管理里查看成员，设置群公告。 | `groups` | 实机未登录提示与上线后功能示意分开展示 | 群聊管理 | 切换附件管理 | 配乐 |
| **B10f** | 56.27–59.63s<br/>`3376–3578` | 附件管理，用目录控制谁能访问文件。 | `attachments` | 展示资料目录和可见权限控件 | 附件管理 | 核验安全边界 | 配乐 |
| **B11** | 59.63–64.18s<br/>`3578–3851` | 接口只限本机，凭据只读挂载，数据单独保存。 | `output-big` | 逐项勾选回环、凭据只读挂载和持久卷，底部仅留一行跨主机提示 | 跨主机可前置 Nginx HTTPS + 私有 CA | 中心圆形遮罩揭开标志 | 配乐收束 |
| **B12** | 64.18–69.50s<br/>`3851–4170` | 部署有问题，欢迎联系咨询。Blazor Server 点 com。 | `lockup` | 微信标志、产品名、咨询语和域名依次落位，末句后保留约 1.25 秒音乐 | AstrBot × WeChat Native<br/>部署有问题欢迎联系咨询 · blazorserver.com | 自然收尾 | 口播后仅配乐尾音，全拍无拟音 |

---

## 五、转场衔接核查（Join Test）与声音设计

### 关键转场衔接表

| 转场点 | 上一拍末尾元素 | 携带要素（Carried Element） | 下一拍起始状态 | 色域切换理由 |
| --- | --- | --- | --- | --- |
| B2 → B3 (`680`) | 仓库内的 `docs/deployment.md` | 同名文件 | IDE 文件树高亮 `docs/deployment.md` | 故事从「下载源码」切换到「AI IDE 托管」 |
| B3 → B4 (`909`) | IDE 对话框输入区 | 同一输入框几何位置 | 微距放大后的提示词输入与发送动作 | 同一界面内镜头推近（无跳跃） |
| B4 → B5 (`1096`) | 发送按钮的蓝色信号点 | 信号点沿轨道展开 | Step 1 三张配置与 Token 卡片 | 从「发出提示」进入「产出真实文件」 |
| B5 → B6 (`1309`) | 3 张文件卡片 | 配置映射为容器和卷 | 双容器与宿主机架构底板 | 文件成为容器的真实挂载项 |
| B8 → B9 (`1907`) | `admin-token` 脱敏管道 | 管道末端脉冲信号 | 完整架构图四段链路依次点亮 | 最后一个凭据就位 → 整套系统联通 |
| B9 → B10a (`2169`) | 架构图左上 `:6185` 箭头 | 从管理端展开表单 | 真实风格的 WeChat Native 面板 | 从「架构视角」进入「使用者真实看到的界面」 |
| B11 → B12 (`3851`) | 3 条安全边界中心节点 | 中心圆形遮罩 | `AstrBot × WeChat Native` 落版 | 母题收敛，完成首尾闭环 |

### 声音设计要点

- **配乐气质**：现代极简电子/科技环境底乐（克制、稳定脉冲、无激进鼓点 Drop、无流行电音人声），在 B8 末端留出约 0.6s 轻呼吸，在 **B9（31.78s / 1907 帧）** 准确进入全曲最饱满的一段（Lift）。
- **音效纪律**：仅在关键物理动作（滑入卡位、轻柔打字、回车提交、锁闭合、状态切换）放置极少、干燥、低音量的实录拟音；**禁用**铃声、叮咚、玻璃/金币声、每个转场滥用 whoosh；**B12 口播后纯音乐无任何音效**。
- **版权与溯源**：使用原创程序配乐，交互拟音通过 `cinetic/kit/scripts/sfx.mjs` 获取，来源见工程内 `CREDITS.md`。

---

## 六、制作参数

Native 镜像按 [metadata.yaml](../metadata.yaml) 采用 `v4.16.0`，覆盖部署文档中的示例版本。普通话男声分段合成，配乐在人声下衰减 10 dB。工程与成片分别存放在 `.scratch/deployment-video/` 和 `.scratch/deployment-video.mp4`。

B10 拆为六个连续镜头。实机截图时 Native 已连接、微信离线，群聊功能另用示意图说明。账号、联系人和附件内容均未入片。
