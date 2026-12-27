# WeChat Native 同机 Docker 部署视频 · 分镜脚本与架构蓝本

2026-12-27 · [部署文档](deployment.md) · [现有部署图](wechat-native-deployment.png) · [产品样式基准](../views/connection/style.css) · [插件标识](../logo.png)

> 本文档为正式建项渲染前的**分镜与架构评审稿**，遵循 `cinetic` / `cinetic-studio` 规范编写。确认架构、文案与待确认清单后，再进入 Remotion 工程搭建、配乐拟音与逐帧渲染质检。

---

## 一、项目 Brief 与成片规格

| 项目 | 设定 |
| --- | --- |
| 产品与功能 | **AstrBot × WeChat Native**：在同一台 Linux 主机上用 Docker Compose 安全部署 `astrbot` 与 `agent-wechat-native`，并通过 Codex / AI IDE 一句提示自动完成部署 |
| 目标受众 | 想把个人微信接入 AstrBot 的自托管开发者、运维与普通插件用户 |
| 核心承诺 | 不用逐条手动敲权限和 YAML，把 `docs/deployment.md` 和一段提示交给 Codex / AI IDE，就能完成双容器安全部署与上线验证 |
| 输入 → 输出 | 输入：`docs/deployment.md` + 一段自然语言提示 → 输出：运行中的双容器（`host` 网络 + `127.0.0.1:6174` + 双 Token 权限隔离）与面板「已连接 · 在线」 |
| 成片规格 | **36 秒**（**2160 帧 @ 60fps**），**1920 × 1080（16:9）**，H.264 Rec.709，响度 `-15 ~ -14 LUFS`（峰值 `< -1 dBTP`） |
| 形式定位 | Launch / Short Explainer（短教程演示片，静音下也可完全看懂） |
| 视觉世界 | **Block Grid**（系统基础设施风），色板直接继承插件面板 [style.css](../views/connection/style.css)：浅底 `#F8FAFC`、卡片 `#FFFFFF`、边框 `#E2E8F0`、主文字 `#0F172A`、次文字 `#475569`、深色场（仅终端 / AI IDE / 架构高潮幕）`#0B1120`；唯一主强调蓝 `#2563EB`（深场 `#60A5FA`），微信在线语义绿 `#10B981` |
| 字体与禁区 | 全片无衬线字体（中文 `PingFang SC` / `Microsoft YaHei UI`，西文 `Geist` / `Inter`，字重 `400–550`）；仅配置块与终端输出使用等宽字体（`JetBrains Mono` / `Geist Mono`）；禁用紫色渐变、霓虹光晕、AI 星星图标、手写体、屏幕震动/闪白与装饰性卡片 |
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

### 图 3：36 秒叙事节奏与四幕结构

```mermaid
flowchart LR
    A1["第 1 幕 · 痛点入戏<br/>(0.0–5.6s · B1–B2)<br/>浅底 · 命令与权限繁琐"] --> A2["第 2 幕 · AI 接管转折<br/>(5.6–11.6s · B3–B4)<br/>深底 · 交给 Codex / AI IDE"]
    A2 --> A3["第 3 幕 · 自动执行 4 步<br/>(11.6–23.0s · B5–B8)<br/>深浅切换 · 配置/拓扑/扫码/Token"]
    A3 --> A4["第 4 幕 · 高潮与落版<br/>(23.0–36.0s · B9–B12)<br/>架构全景亮灯 → 面板在线 → 落版"]
```

---

## 三、故事结构、概念选择与母题（Cinetic 规范）

### 故事五要素（`BEATS.md` 首块）

1. **主角（Who）**：想把个人微信接入 AstrBot 的开发者。
2. **渴望与代价（Want & Cost）**：想在自己的 Linux 主机上安全跑通双容器；但手动部署要记 `server.toml`、`10001:10001`、`chmod 600`、`network_mode: host`、`admin-token` JSON 落盘和容器内路径映射，越滚越长容易出错。
3. **转折（Turn，约 20%）**：切入 **Codex / AI IDE** 工作区，把 `docs/deployment.md` 拉入上下文，只打一句提示，AI 接管整个部署流程。
4. **连贯动作（Steps）**：AI 基于同一份 `wechat-bot` 工程依次完成 4 个因果步骤——写 `server.toml` 与权限 `600` 的双 Token → 写加固后的 `compose.yaml` 并构建双容器拓扑 → `docker compose up -d` 并引导手机扫码确认 → 签发不回显明文的 `admin-token` → 填入容器内路径验证面板在线。
5. **回报（Payoff）**：全景架构图沿 `127.0.0.1:6174` 瞬间点亮，面板显示「已连接 · 微信在线」，开场繁琐的命令堆叠已收束为 3 条清晰的安全边界与稳定运行的服务。

### 概念选择

- `Concept: Before & After（前后反差）+ Map & Dive（架构俯瞰与下钻）`，因为部署教程同时包含「手动繁琐 vs AI 托管」的强烈效率反差，以及双容器网络/挂载关系的系统空间表达。
- **淘汰候选**：
  - *纯终端录屏（One task start to finish）*：难以直观展现 `host` 网络、只读挂载与双 Token 隔离边界。
  - *纯文字卡片轮播（The case）*：缺乏真实产品界面与系统架构质感，违反 Cinetic “让结果发生于真实界面”的原则。

### 标志性视觉母题（Signature Motif）

- **沿 `127.0.0.1:6174` 轨道流动的蓝色信号点（`#2563EB`）**：
  - 第 0 帧以终端光标/蓝色脉冲出现；
  - 穿过 Codex 提示输入框变成部署任务节点；
  - 在 B6–B9 沿着宿主机拓扑连线流动并点亮双容器与数据卷；
  - 在 B10 收敛为 WeChat Native 面板中的绿色「微信在线」状态灯（`#10B981`）；
  - 在 B12 落版时收束为 `AstrBot × WeChat Native` 标志旁的静谧光点。

### 纯文案通读校验（Play the words alone）

全片仅使用短促、单行居中、无多余句号/感叹号的中文短句（1080p 下字号约 `52–68px`，字重 `450–520`）：

1. 手动部署，要记很多细节（B1–B2）
2. 最省事的部署，交给 Codex / AI IDE（B3）
3. 一段提示，让 AI 自动完成部署（B4，核心金句）
4. 先准备配置与 600 权限凭据（B5）
5. 双容器 host 网络，本机直连 6174（B6）
6. 启动容器，扫码登录微信（B7）
7. 独立签发管理 Token，不回显明文（B8）
8. 整套部署，一次点亮（B9，海报帧/高潮）
9. 填入容器内路径，面板即刻在线（B10）
10. 安全边界清晰，数据卷持久保留（B11）
11. AstrBot × WeChat Native（B12 落版）
    - 部署有问题欢迎联系咨询 · blazorserver.com

### 片中展示的 Codex / AI IDE 提示词原文（可真实复制使用）

```text
请严格按 docs/deployment.md 在当前 Linux 主机完成同机 Docker 部署：
1. 生成 /opt/agent-wechat-native/server.toml 和 api-token（10001:10001, 600）及 admin-token 占位文件；
2. 编写 host 网络、只读加固的 compose.yaml 并启动容器；
3. 登记 local 服务，引导我创建账号并扫码登录微信；
4. 用 Native CLI 签发独立 admin-token（不要在终端回显明文），重建 astrbot 挂载检查；
5. 最后告诉我 AstrBot 表单应填写的容器内路径与连接验证结果。
```

> 画面处理：提示词输入框展示核心首句并快速滚动到完整 5 条，保持打字速度自然（不整段瞬爆），其余部分在 B4 的卡片中以清晰可读的排版呈现。

---

## 四、逐拍分镜表（36s · 2160 帧 @ 60fps）

> 相邻两拍均使用不同构图标签（Composition Tag）；全片第 0 帧即处于运动中，无静态片头、无淡入黑场、无片尾音效。

| 拍号 | 时间 / 帧段 | 构图标签 | 视觉画面与动效细节 | 屏幕文案 / 关键元素 | 衔接下一拍（Join） | 声音设计 |
| --- | --- | --- | --- | --- | --- | --- |
| **B1** | 0.0–2.8s<br/>`0–168` | `macro-stack` | **第 0 帧即在运动**：浅底 `#F8FAFC`，`mkdir` / `chown 10001:10001` / `chmod 600` / `compose.yaml` 四张配置卡片自右向左快速滑入微错位堆叠，蓝色信号点沿左侧行号边缘游走 | `手动部署，要记很多细节`；卡片上真实命令关键词 | 镜头平滑拉远，堆叠卡片展开为双列清单 | 低沉轻拍底乐直接进入；轻干键盘敲击声 |
| **B2** | 2.8–5.6s<br/>`168–336` | `split-pain` | 左侧显示 5 个步骤索引，右侧高亮 `host` / `6174` / `600` / `admin-token` / `container path` 等易错点，蓝色指示光标在两列间来回跳转 | 步骤清单 + 5 枚浅灰标签（不堆满全屏） | 整帧色域切为深底 `#0B1120`：右侧文档卡片飞入 IDE 左侧文件树 | 一次克制的低频切场瞬态 |
| **B3** | 5.6–8.6s<br/>`336–516` | `workspace-reveal` | **核心转折**：深底 `#0B1120`，高还原 **Codex / AI IDE** 窗口，左侧文件树高亮 `docs/deployment.md`，蓝色信号点把该文件拖入右侧对话上下文 chip | `最省事的部署，交给 Codex / AI IDE` | 镜头推镜下钻至对话框输入框（宏观→微距） | 音乐律动上扬一拍；轻脆的放置确认音 |
| **B4** | 8.6–11.6s<br/>`516–696` | `prompt-macro` | **核心金句特写**：微距推近输入框，真实打字呈现提示词首句并展开 5 条任务列表；按下发送键（蓝色按钮轻微下压反馈），信号点变为执行态 | `一段提示，让 AI 自动完成部署` | 发送按钮的蓝色信号点拉出时间轴，向右推进到 Step 1 | 自然打字音（克制音量）+ 轻柔回车落键 |
| **B5** | 11.6–14.3s<br/>`696–858` | `file-cards` | AI 任务条勾选 Step 1；浅底 `#F8FAFC` 切回，依次滑出 3 个极简结构卡：`server.toml`（`644` · `127.0.0.1:6174`）、`api-token`（`600` · `10001`）、`admin-token` 占位（`600` · `10001`），锁图标逐个闭合 | `先准备配置与 600 权限凭据` | 三张文件卡向两侧收缩，中央腾空长出宿主机底板 | 3 次干脆轻响（间隔递增节奏） |
| **B6** | 14.3–17.3s<br/>`858–1038` | `iso-architecture` | **架构构建**：等距轻视角（倾角 `≤12°`）浮现 `Linux 宿主机 (network_mode: host)` 线框，左右两侧立起 `AstrBot` 与 `agent-wechat-native` 容器块（标出 `read_only`、`cap_drop: ALL`），中间拉出 `127.0.0.1:6174 HTTP/SSE` 连线与三个数据卷 | `双容器 host 网络，本机直连 6174` | 镜头沿着 `agent-wechat-native` 容器下钻进入执行终端 | 低频机械卡位轻声；信号流低柔铺底 |
| **B7** | 17.3–20.3s<br/>`1038–1218` | `terminal-flow` | 深底 `#0B1120` 简洁终端：`docker compose config --quiet` → `up -d` → `wx config server add local` → `accounts create --alias me`，右侧弹出微信二维码确认卡，绿点亮起表示手机确认完成 | `启动容器，扫码登录微信` | 二维码卡片收折为账号 ID chip `acc_...`，飞入管道入口 | 轻柔执行节拍；无叮咚/铃声，用短促木质确认音 |
| **B8** | 20.3–23.0s<br/>`1218–1380` | `security-pipe` | 管道脱敏示意图：`tokens create --scopes admin` 的 JSON 输出流经隐藏脱敏闸门（明文字段显示为 `••••••`），只将字节写入 `/opt/agent-wechat-native/admin-token (600)` 并标出「仅挂载至 AstrBot」，不打印明文 | `独立签发管理 Token，不回显明文` | 管道末端蓝色脉冲炸开，镜头平滑拉远至整幅架构图 | 音乐进入 0.6s 呼吸减淡，为 B9 高潮蓄力 |
| **B9** | 23.0–26.0s<br/>`1380–1560` | `full-map-spectacle` | **全片高潮 / Spectacle + Poster Frame（推荐海报帧：`24.5s / 1470 帧`）**：完整呈现图 1 同机 Docker 部署架构图；浏览器 `:6185` → `AstrBot` ↔ `127.0.0.1:6174 (HTTP/SSE)` ↔ `agent-wechat-native` ↔ `微信服务` 四段链路按因果依次亮起蓝色信号点，下方三枚数据卷与两枚 Token 挂载虚线稳稳发光 | `整套部署，一次点亮` | 镜头沿 `:6185` 箭头上推，直接钻入「管理端浏览器」内的真实面板 | 音乐主高潮（Lift）准确落在第 `1380` 帧！ |
| **B10** | 26.0–29.5s<br/>`1560–1770` | `panel-macro` | **产品面板微距**：忠实还原 `AstrBot` 机器人表单核心字段（`server_url: http://127.0.0.1:6174`、`/run/secrets/wechat-api-token`、`/run/secrets/wechat-admin-token`），随后滑切至 **WeChat Native 面板** 连接概览卡，状态由检测中变为 **「已连接 · 微信在线」**（`#10B981`） | `填入容器内路径，面板即刻在线` | 「在线」绿色状态点放大并稳定，右侧浮出三条简洁核验结果 | 干脆的切换与状态就绪低频轻击 |
| **B11** | 29.5–33.0s<br/>`1770–1980` | `output-big` | 浅底 `#F8FAFC`，回扣开场繁琐的命令行——左侧旧命令堆叠淡出收起，中央大比例呈现 3 条清晰边界：`6174 仅本机回环` · `双 Token 只读隔离` · `数据卷持久保留`（底部小字一行顺带提示：跨主机可前置 Nginx HTTPS + 私有 CA） | `安全边界清晰，数据卷持久保留` | 三枚边界图标向中心微收，让出标志位置 | 配乐平稳回落至尾声织体 |
| **B12** | 33.0–36.0s<br/>`1980–2160` | `lockup` | **结尾落版（3.0s，纯音乐无音效）**：绿色在线圆点与蓝色信号点并肩落位，展现 **AstrBot × WeChat Native** 标志与 `logo.png`，下方居中单行展示个人网站与咨询引导，画面保持极其轻微的呼吸漂移至最后一帧（无静态僵死） | `AstrBot × WeChat Native`<br/>`部署有问题欢迎联系咨询 · blazorserver.com` | 自然收尾 | **仅配乐自然尾音，禁止任何音效** |

---

## 五、转场衔接核查（Join Test）与声音设计

### 关键转场衔接表

| 转场点 | 上一拍末尾元素 | 携带要素（Carried Element） | 下一拍起始状态 | 色域切换理由 |
| --- | --- | --- | --- | --- |
| B2 → B3 (`336`) | 右侧 `deployment.md` 卡片 | 文档卡片 + 蓝色信号点 | IDE 文件树高亮 `docs/deployment.md` | 故事从「手动繁琐」切换到「AI IDE 托管」 |
| B3 → B4 (`516`) | IDE 对话框输入区 | 同一输入框几何位置 | 微距放大后的提示词输入与发送动作 | 同一界面内镜头推近（无跳跃） |
| B4 → B5 (`696`) | 发送按钮的蓝色信号点 | 信号点沿轨道展开 | Step 1 三张配置与 Token 卡片 | 从「发出提示」进入「产出真实文件」 |
| B5 → B6 (`858`) | 3 张文件卡片 | 文件落位到容器挂载插槽 | 双容器与宿主机架构底板 | 文件成为容器的真实挂载项 |
| B8 → B9 (`1380`) | `admin-token` 脱敏管道 | 管道末端脉冲信号 | 完整架构图四段链路依次点亮 | 最后一个凭据就位 → 整套系统联通 |
| B9 → B10 (`1560`) | 架构图左上 `:6185` 箭头 | 沿箭头下钻进入浏览器 | 真实风格的 WeChat Native 面板 | 从「架构视角」进入「使用者真实看到的界面」 |
| B11 → B12 (`1980`) | 3 条安全边界中心节点 | 蓝色节点 + 在线绿点 | `AstrBot × WeChat Native` 落版 | 母题收敛，完成首尾闭环 |

### 声音设计要点

- **配乐气质**：现代极简电子/科技环境底乐（克制、稳定脉冲、无激进鼓点 Drop、无流行电音人声），在 B8 末端留出约 0.6s 轻呼吸，在 **B9（23.0s / 1380 帧）** 准确进入全曲最饱满的一段（Lift）。
- **音效纪律**：仅在关键物理动作（滑入卡位、轻柔打字、回车提交、锁闭合、状态切换）放置极少、干燥、低音量的实录拟音；**禁用**铃声、叮咚、玻璃/金币声、每个转场滥用 whoosh；**B12 落版纯音乐无任何音效**。
- **版权与溯源**：正式制作时通过 `cinetic/kit/scripts/sfx.mjs` 选择授权音频并在工程中生成 `CREDITS.md`。

---

## 六、制作前待确认清单

请审阅上面的架构图和 12 拍分镜，确认以下 6 项后即可进入 `new-film.mjs` 建项与渲染制作：

1. **Native 镜像版本号**：[deployment.md](deployment.md) 当前写的是 `v4.12.1`，而 [metadata.yaml](../metadata.yaml) 推荐 `v4.16.0`（且近期已发布 `v4.18.0`）。视频中 `compose.yaml` 里的镜像标签希望展示 `v4.12.1`（严格跟文档一致）还是 `v4.16.0`？
2. **画幅比例**：默认 **16:9 横屏（1920×1080）**（适合 README / B 站 / YouTube），还是需要同时/改为 **9:16 竖屏**（适合视频号 / 抖音 / 小红书）？
3. **跨主机 HTTPS 说明**：当前仅在 B11 底部留一行提示「跨主机可前置 Nginx HTTPS + 私有 CA」。是否需要多加 3–4 秒（总长约 40s）专门画 Nginx `8443` 架构？
4. **音频与环境**：本机当前 `node v24.18.1` / `pnpm` / `npx` 已就绪，但 PATH 暂未安装 `ffmpeg`。是否允许我用 winget 或本地方式补装 `ffmpeg` 以启用 Cinetic 全套逐帧质检和响度归一化（还是先做无音轨/纯 Remotion 版本）？
5. **工程与成片目录**：Remotion 工程建议放在仓库外或 `.scratch/deployment-video/`（避免污染 Git），最终导出 mp4 放哪（例如 `docs/deployment-video.mp4` 或你指定的目录）？
6. **结尾个人网站与咨询引导**：B12 落版默认使用 [metadata.yaml](../metadata.yaml) 中登记的个人网站 `blazorserver.com`（文案：`部署有问题欢迎联系咨询 · blazorserver.com`）。请确认是否沿用该域名，或替换为其他站点/联系方式？
