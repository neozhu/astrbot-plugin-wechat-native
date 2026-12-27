# Docker 部署：同一台 Linux 主机

[返回 README](../README.md) · [机器人配置](configuration.md) · [运维说明](operations.md)

下文使用推荐版本 Native `v4.18.0`。已有绑定和状态库的实例在 Native `v2.7.1` 至 `v2.8.0` 仍可接收事件；
首次绑定需要 Native `v2.9.0` 或更高版本。[Native v4.1.0 兼容性核查](agent-wechat-v4.1.0-compatibility.md)

需要 Docker Compose 和 OpenSSL。已有部署请在**原 Compose 项目**中修改，保留项目名和数据卷。

两个服务都使用 **host 网络**，因此 AstrBot 可通过 `http://127.0.0.1:6174` 访问 Native，
不配置 `ports`。Native 的默认监听地址也保持为本机地址。
同机 HTTP 无需生成证书。跨主机部署请先看 [HTTPS 与私有 CA 部署](#https-与私有-ca-部署)。

![同机 Docker 部署图。管理端通过 6185 访问 AstrBot，插件通过本机 6174 连接 Native，两个容器各自挂载数据卷。](wechat-native-deployment.png)

## 1. 准备 Native 配置和 Token

全新部署时先创建工作目录及配置目录：

```bash
mkdir -p wechat-bot
cd wechat-bot
sudo mkdir -p /opt/agent-wechat-native
sudoedit /opt/agent-wechat-native/server.toml
```

在 `server.toml` 中写入：

```toml
schemaVersion = 1
listen = "127.0.0.1:6174"
dataDir = "/var/lib/agent-wechat"
tokenFile = "/run/secrets/wechat-api-token"
```

生成 Token 并设置权限。**已有 Token 会保留，不要覆盖正在使用的凭据。**
Native 容器用户为 UID/GID `10001`；Token 文件保持 `600`，只读挂载。

```bash
sudo sh -c '
  umask 077
  test -f /opt/agent-wechat-native/api-token ||
    openssl rand -hex 32 > /opt/agent-wechat-native/api-token
'
sudo chown 10001:10001 /opt/agent-wechat-native/api-token
sudo chmod 600 /opt/agent-wechat-native/api-token
sudo chmod 644 /opt/agent-wechat-native/server.toml
```

同时准备独立的管理 Token 文件。先创建空文件，待步骤 3 中 Native 启动并创建账号后再签发凭据。
文件必须在启动 Compose 前存在，下面的命令会保留已有内容：

```bash
sudo sh -ec '
  umask 077
  path=/opt/agent-wechat-native/admin-token
  if [ ! -e "$path" ]; then
    : > "$path"
  fi
  test -f "$path"
  chown 10001:10001 "$path"
  chmod 600 "$path"
'
```

## 2. 创建 compose.yaml

```yaml
services:
  astrbot:
    image: soulter/astrbot:latest
    container_name: astrbot
    restart: unless-stopped
    network_mode: host

    environment:
      TZ: Asia/Shanghai

    volumes:
      - astrbot_data:/AstrBot/data
      - /opt/agent-wechat-native/api-token:/run/secrets/wechat-api-token:ro
      - /opt/agent-wechat-native/admin-token:/run/secrets/wechat-admin-token:ro

    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"

  agent-wechat:
    image: ghcr.io/thisnick/agent-wechat-native:v4.18.0
    container_name: agent-wechat
    restart: unless-stopped
    network_mode: host
    user: "10001:10001"
    read_only: true

    cap_drop:
      - ALL

    security_opt:
      - no-new-privileges:true

    environment:
      TZ: Asia/Shanghai
      TMPDIR: /var/cache/agent-wechat

    tmpfs:
      - /tmp:rw,noexec,nosuid,size=64m,mode=1777

    volumes:
      - agent_wechat_native_data:/var/lib/agent-wechat
      - agent_wechat_native_scratch:/var/cache/agent-wechat
      - /opt/agent-wechat-native/server.toml:/etc/agent-wechat/server/config.toml:ro
      - /opt/agent-wechat-native/api-token:/run/secrets/wechat-api-token:ro

    stop_grace_period: 30s

volumes:
  astrbot_data:
  agent_wechat_native_data:
  agent_wechat_native_scratch:
```

[附件库](features.md#微信附件库)固定保存在 `/AstrBot/data/plugin_data/astrbot_plugin_wechat_native/attachments/`，随 `astrbot_data` 一起持久化和备份，无需额外挂载。旧配置 `attachments_dir` 已失效。若曾绑定其他目录，升级前请备份原库和 AstrBot 数据。路径不匹配时插件会暂停附件读写，不会自动迁移或创建空库。恢复前需迁移完整实例目录并同步更新 Plugin KV 绑定路径，保留原库 ID。

`astrbot_data` 保存 AstrBot 配置、会话及插件回执，`agent_wechat_native_data` 保存 Native 账号和登录状态；
升级时保留它们。不要用 `docker compose down -v` 删除登录数据。
`agent_wechat_native_scratch` 是临时快照空间，需要预留磁盘容量。
若自行将 AstrBot 改为非 root 用户，还需保证该用户可读挂载的 Token 文件。

## 3. 启动服务并登录微信

```bash
docker compose config --quiet
docker compose up -d
docker compose logs --tail=50 agent-wechat astrbot
```

首次在 Native 容器内登记本机服务，并查询账号：

```bash
docker compose exec agent-wechat wx config server add local --url http://127.0.0.1:6174 --token-file /run/secrets/wechat-api-token
docker compose exec agent-wechat wx --server-name local accounts list
```

没有账号时创建一个，再按提示扫码或在手机确认。已有账号时使用原账号，不要重复创建。

```bash
docker compose exec agent-wechat wx --server-name local accounts create --alias me
docker compose exec agent-wechat wx --server-name local --account me auth login
docker compose exec agent-wechat wx --server-name local accounts list
```

记下返回的账号 `id`。如需使用已有官方微信资料，按
[Native 登录说明](https://github.com/thisnick/agent-wechat/blob/v4.1.0/docs/src/content/docs/zh-cn/start/connect.mdx)
挂载资料目录；使用期间保持官方客户端关闭。

### 签发并保存管理 Token

在宿主机安装 Python 3，用于读取 Native CLI 返回的 JSON。将下方 `ACCOUNT_ID` 替换为刚才查询到的
Native 账号 `id`，在 `compose.yaml` 所在目录执行。管理 Token 由 Native 签发并登记，
不能用 `openssl rand` 生成任意字符串来代替。

```bash
ACCOUNT_ID='替换为实际的Native账号ID'

if sudo test -s /opt/agent-wechat-native/admin-token; then
  echo 'admin-token 已存在，保留原凭据'
else
  set -o pipefail
  docker compose exec -T agent-wechat wx --server-name local --json \
    tokens create astrbot-group-admin --accounts "$ACCOUNT_ID" --scopes admin \
    | sudo python3 -c '
import json
import sys
from pathlib import Path

token = json.load(sys.stdin).get("token")
if not isinstance(token, str) or not 32 <= len(token) <= 1024:
    raise SystemExit("Native 未返回有效 Token，文件未写入")
if any(ord(c) < 33 or ord(c) > 126 for c in token):
    raise SystemExit("Token 含非法字符，文件未写入")
path = Path("/opt/agent-wechat-native/admin-token")
if path.stat().st_size:
    raise SystemExit("admin-token 已有内容，未覆盖")
with path.open("w", encoding="ascii") as output:
    output.write(token + "\n")
'
fi

sudo chown 10001:10001 /opt/agent-wechat-native/admin-token
sudo chmod 600 /opt/agent-wechat-native/admin-token
```

脚本只把返回 JSON 的 `token` 字段写入文件，不在终端显示凭据。已有非空文件不会自动重新签发。
查询已登记的 Token 及其账号范围、scopes，可执行：

```bash
docker compose exec agent-wechat wx --server-name local tokens list
```

各项功能需要的 scopes 如下，依据 [Native v2.7.1 Token 文档](https://github.com/thisnick/agent-wechat/blob/v2.7.1/docs/src/content/docs/reference/tokens.mdx)：

| 凭据或功能 | 所需 scopes |
|---|---|
| 日常机器人：历史、群资料、成员、SSE | `read` |
| 日常机器人：文本、图片、语音发送及撤回自身消息 | `send`；撤回目标读取还需要 `read` |
| 日常机器人：图片、语音、PDF 等附件读取 | `media`，并保留 `read` |
| 独立管理 Token：机器人自身群昵称、群改名 | `admin`，限制到当前 Native 账号 |
| 微信收藏笔记（Native v4.5.0） | 创建使用独立管理 Token 的 `admin`。搜索（v4.17.0 起）使用日常 Token 的 `read`。取回还需要 `media` 和 `send` |
| 运维 CLI：登录、连接、断开账号 | `login`；本例 CLI 使用已有 owner 凭据 |
| 标记已读 | `read-state`，本插件的新工具不需要 |
| Native 通话 | `calls`，本插件不需要 |

为日常机器人另行签发受限 Token 时，使用 `--scopes read --scopes send --scopes media`。
要使用微信收藏笔记，请将 Compose 中 `agent-wechat` 服务的镜像标签设为 `v4.5.0` 或更新版本。 [收藏笔记用法](features.md#微信收藏笔记native-v450)
本部署最初生成的 `api-token` 是 `server.toml` 配置的 owner 凭据，已覆盖这些权限；不要覆盖它来改 scope。
上面的 `admin-token` 是独立签发的凭据。[Native v2.7.1 的 scope 检查](https://github.com/thisnick/agent-wechat/blob/v2.7.1/packages/native-client-rust/crates/wechat-api/src/lib.rs#L103-L113)允许 `admin` 通过其他 scope 的检查，
所以管理 Token 不必再叠加 `read`、`send` 或 `media`。插件仍将日常与群管理请求交给各自客户端。

如果是在已有部署中补充管理文件和挂载，执行以下命令应用 Compose 修改，并确认 AstrBot 可读到非空文件。
检查命令只读取文件大小，不显示 Token：

```bash
docker compose config --quiet
docker compose up -d --force-recreate astrbot
docker compose exec -T astrbot python -c \
  'from pathlib import Path; assert Path("/run/secrets/wechat-admin-token").stat().st_size > 0; print("管理 Token 文件已挂载")'
```

## 4. 配置 AstrBot 机器人

打开 `http://宿主机IP:6185`，按启动日志中的初始凭据登录并修改密码。
按 [README 的安装步骤](../README.md#安装与配置)添加插件，再在 WeChat Native 机器人表单中填写以下参数。

- `server_url`：`http://127.0.0.1:6174`
- `ca_cert`：同机 HTTP 留空
- `account_id`：上一步返回的实际账号 ID
- `token_file`：`/run/secrets/wechat-api-token`
- `admin_token_file`：`/run/secrets/wechat-admin-token`
- `token`：留空

需要使用新工具时，继续填写：

- `enable_history_tools`：`true`，启用当前聊天历史和群资料读取。
- `enable_wechat_actions`：`true`，启用群昵称、群改名、自身消息撤回和管理员私聊的[收藏笔记](features.md#微信收藏笔记native-v450)。
- `wechat_action_admins`：管理员真实 `senderId` 列表，例如 `["wxid_admin"]`。群改名和撤回只允许这些账号；空列表不授权任何人。

`api-token` 和 `admin-token` 的宿主机目录都是 `/opt/agent-wechat-native/`，**机器人必须填上面列出的容器内路径**。
这两个路径也是新建机器人表单的默认值；已有配置不会自动覆盖，非 Docker 部署按实际路径填写。
为机器人选择 AstrBot 配置文件和模型，再启用机器人。[机器人配置](configuration.md)
管理面板 6185 仅向管理网络开放，Native 6174 保持本机访问。

## 5. 检查连接

进入 **插件管理 → WeChat Native → 可视化视图 → WeChat Native 面板**：
“已连接”表示 Native API 验证通过；“在线 / 离线”单独表示微信账号状态。
检测不发送消息，也不验证模型和发送权限，最后还需人工测试私聊及群内真正 @回复。

用量统计和扫码登录的说明见 [WeChat Native 面板](operations.md#wechat-native-面板)。

排查网络时，可从 AstrBot 容器执行只读检查，不输出 Token：

```bash
docker compose exec -T astrbot python - <<'PY'
import json
from pathlib import Path
from urllib.request import Request, urlopen

token = Path("/run/secrets/wechat-api-token").read_text().strip()
req = Request("http://127.0.0.1:6174/v1/status",
              headers={"Authorization": "Bearer " + token})
with urlopen(req, timeout=5) as response:
    print("Native 服务状态:", json.load(response).get("state"))
PY
```

## 其他网络环境

- **Windows / macOS Docker Desktop**：本例的 host 网络需先在设置中启用，文件权限也需按宿主环境调整；见 [Docker host 网络说明](https://docs.docker.com/engine/network/drivers/host/)。
- **Native 在另一台主机**：填 AstrBot 实际可达的 HTTPS 地址或加密隧道入口；Token 文件需在 AstrBot 所在主机另行准备并挂载。
- **AstrBot 使用 bridge 网络**：容器里的 `127.0.0.1` 指向它自己。只加入同一网络或增加端口映射，不能让 Native 的 loopback 监听自动对外可达，需提供受保护的可达入口。

跨主机使用 HTTPS 或受保护隧道；反向代理需关闭 SSE 缓冲并允许长连接。

## HTTPS 与私有 CA 部署

| 使用场景 | `server_url` 示例 | `ca_cert` |
| --- | --- | --- |
| 同机 host 网络 | `http://127.0.0.1:6174` | 留空，HTTP 忽略此项 |
| HTTPS，容器已信任签发机构 | `https://native.example.com` | 留空，使用系统默认 CA |
| HTTPS，内网私有 CA | `https://192.168.1.20:8443` | 填 CA 证书内容或容器内路径 |

**已有机器人切换前**，先核对未确认的发送和管理操作，停用机器人并备份插件数据。状态库按 API 地址、账号和机器人实例隔离。
从 HTTP 改到 HTTPS 会使用另一份状态库。首次绑定从当前最新事件之后接收，切换期间的消息可能被跳过。原库保留，旧游标和回执不会自动迁移。
仅更新 `ca_cert` 并保持原地址不变时，仍使用原状态库。详见[运维说明](operations.md)。

下面以 Native 主机 `192.168.1.20`、AstrBot 主机 `192.168.1.30` 为例，请替换为实际内网地址。
Native 仍监听 `127.0.0.1:6174`，由同机 Nginx 提供 HTTPS。防火墙仅允许 AstrBot 主机访问 TCP 8443。
已有 HTTPS 入口可直接跳到[配置 AstrBot](#配置-astrbot-的证书)。

### 生成 CA 和服务器证书

已有私有 CA 时，请管理员签发包含实际访问地址的服务器证书，并提供 CA 公共证书。自行签发可在受控 Linux 环境下使用 OpenSSL 3。
以下命令仅用于首次创建。为 CA 私钥设置并妥善保存口令，签发时需要再次输入。请在同一终端执行。

```bash
umask 077
mkdir -m 700 native-pki && cd native-pki || exit 1
openssl req -x509 -newkey rsa:3072 -sha256 -days 3650 \
  -keyout ca.key -out ca.pem -subj "/CN=Native Private CA" \
  -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
  -addext "keyUsage=critical,keyCertSign,cRLSign"
```

服务器证书的 `subjectAltName`（SAN）必须包含 AstrBot 访问的 IP 或域名。
若使用域名，把下面的 `IP:192.168.1.20` 改成 `DNS:native.example.com`，并确保 AstrBot 容器能解析该域名。

```bash
openssl req -new -newkey rsa:2048 -noenc -keyout server.key \
  -out server.csr -subj "/CN=Native API"
cat > server.ext <<'EOF'
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=IP:192.168.1.20
EOF
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key \
  -days 365 -sha256 -extfile server.ext -out server.crt
openssl verify -CAfile ca.pem -purpose sslserver server.crt
```

确认输出 `server.crt: OK`。通过可信渠道分发文件，按以下用途保存。

| 文件 | 保存位置 |
| --- | --- |
| `ca.key` | 仅签发端离线保管，用于续签，禁止上传或挂载到容器 |
| `server.crt`、`server.key` | Native 主机的 Nginx，私钥仅允许服务所需用户读取 |
| `ca.pem` | AstrBot 主机，用于验证服务端身份。表单中只能粘贴公共证书，不能粘贴私钥 |

### 配置 Nginx 反向代理

在 Native 主机安装 Nginx。将上一步的服务器证书和私钥安全传到该主机，在文件所在目录执行以下命令。
示例假设 Nginx 主进程以 root 启动，且 `http` 块包含 `/etc/nginx/conf.d/*.conf`。

```bash
sudo install -d -m 700 /etc/nginx/native-tls
sudo install -m 600 server.key server.crt /etc/nginx/native-tls/
sudoedit /etc/nginx/conf.d/native.conf
```

写入以下内容。保留 `/v1/` 路径，关闭 SSE 响应缓冲，并根据实际媒体上传大小调整请求体上限。

```nginx
server {
    listen 192.168.1.20:8443 ssl;
    ssl_certificate     /etc/nginx/native-tls/server.crt;
    ssl_certificate_key /etc/nginx/native-tls/server.key;

    location /v1/ {
        allow 192.168.1.30;
        deny all;
        client_max_body_size 128m;
        proxy_pass http://127.0.0.1:6174;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_read_timeout 1h;
    }
}
```

执行 `sudo nginx -t && sudo systemctl reload nginx`。若使用中间 CA，`ssl_certificate` 文件应依次包含服务器证书和中间证书。
参考 [OpenSSL 签发选项](https://docs.openssl.org/3.0/man1/openssl-x509/)、[Nginx HTTPS 配置](https://nginx.org/en/docs/http/configuring_https_servers.html)和[代理配置](https://nginx.org/en/docs/http/ngx_http_proxy_module.html)。

### 配置 AstrBot 的证书

在 AstrBot 主机上准备好原有 Token 文件及挂载。私有 CA 可任选一种方式配置。

- **直接粘贴**：将 `ca.pem` 的完整内容粘贴到机器人表单的 `ca_cert`，保留每张证书的 `-----BEGIN CERTIFICATE-----` 和 `-----END CERTIFICATE-----`。无需挂载文件。
- **只读挂载**：将 `ca.pem` 放到 AstrBot 主机的 `/opt/agent-wechat-native/ca.pem`，确保容器用户可读。在原 Compose 的 `services.astrbot.volumes` 列表中追加以下一行，保留原数据卷和 Token 挂载。

```yaml
      - /opt/agent-wechat-native/ca.pem:/run/secrets/native-ca.pem:ro
```

新增挂载后，在原 Compose 项目中执行 `docker compose config --quiet && docker compose up -d --no-deps astrbot`。
回到机器人表单，将 `ca_cert` 设为 **容器内路径** `/run/secrets/native-ca.pem`。

### 验证 HTTPS 并启用机器人

先在 AstrBot 主机上使用收到的 `ca.pem` 验证证书链和地址。域名方式请将 `-verify_ip 192.168.1.20` 换成
`-verify_hostname native.example.com -servername native.example.com`，并同步修改连接地址。

```bash
openssl s_client -connect 192.168.1.20:8443 -CAfile ca.pem \
  -verify_ip 192.168.1.20 -verify_return_error -brief </dev/null
```

确认出现 `Verification: OK`。此步骤只检查 TLS。将机器人 `server_url` 设为 `https://192.168.1.20:8443`，
保留账号 ID 和 Token 配置，保存并启用机器人。在 WeChat Native 面板检查连接，再发送新消息验证 SSE 收取。
上文第 5 步的本机 HTTP 检查不会经过 HTTPS 代理。

- **提示 ca_cert 无效**：检查容器内路径、文件权限、PEM 首尾标记以及是否误贴私钥。
- **证书验证失败**：核对 SAN、签发 CA、代理返回的中间证书、系统时间和有效期。不要关闭证书校验。
- **已连接但收不到消息**：检查微信在线状态、代理缓冲和长连接超时。
- **续签**：用 `openssl x509 -in server.crt -noout -dates` 查看有效期。在到期前用原 CA 重新签发并部署服务器证书和对应私钥，检查并重载 Nginx。若更换 CA，也要更新 AstrBot 的 `ca_cert`。单文件挂载在宿主机替换文件后可用 `docker compose up -d --no-deps --force-recreate astrbot` 重新挂载。
