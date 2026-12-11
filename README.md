# lunadash

跨平台服务器管理面板（Python + FastAPI + 原生 ES Modules + Bootstrap 5）。

> 状态：**v3 / LCHP 混合业务端口已落地**。LunaDash 与 LunaConn 子机之间只使用
> 一个 `17890/TCP+UDP` 端口，RDP、SSH、文件、状态、控制全部走 LCHP 多流；
> 不再有连接器选择、`connector` 字段或直连目标 3389 的旁路。
> 协议见 [docs/lunaconn-hybrid-protocol.md](docs/lunaconn-hybrid-protocol.md)，
> 运维/API 说明见 [docs/lunaconn.md](docs/lunaconn.md)。

## 功能

- 首次初始化：管理员账号 + 主密码（scrypt → Fernet），远程凭据加密落盘。
- JWT 登录、admin/operator 两级角色、按实例授权、用户删除保护。
- 服务器列表：搜索、勾选、在线状态、主机/peer 端点、分组；真实服务器绑定 LunaConn 节点。
- **LunaConn 远程桌面**：RDP 字节经 LCHP `rdp` 流到面板的 loopback listener，
  aardwolf 再消费；浏览器 canvas 仍只看到 JPEG/PNG 脏矩形。
- **SSH 终端**：LunaConn 代理本机 sshd，面板用 AsyncSSH 通过 LCHP `ssh` 流
  建立 shell，浏览器终端直接交互。
- **文件管理**：通过 LCHP `file` 流浏览/上传/下载/删除，受子机根目录白名单限制。
- **状态监控**：LunaConn 每 5 秒推送 CPU/内存/磁盘/网络，写入现有大盘。
- **双向建连 + 自动重试**：双方都能 dial/accept；每 `retry_interval`（默认 10 秒）
  对未连接 peer 重试，UDP 优先、TCP 回退。
- 内置 3 台 `kind=mock` 演示实例：无需真实服务器即可体验完整 LunaConn 帧流/输入链路。
- 可搜索单选/多选选择器；双平台启动脚本；旧 SQLite 自动迁移。

![LunaConn 真实 Windows 10 桌面](docs/assets/lunaconn-real-win10.png)

*真实 Windows 10 Pro VM 通过 LunaConn 在浏览器中显示（架构升级前截图；RDP 画面链路仍然保留）。*

## 安装（交互式）

仓库自带零依赖安装器（只需 Python 3.11+），引导完成服务端与子机配置：

```bash
python install.py            # 交互式菜单
python install.py server     # 控制机：面板
python install.py client     # 目标机：LunaConn agent
```

Windows 可双击 `install.bat`，Linux/macOS 可用 `bash install.sh`。

安装器会创建虚拟环境、安装依赖、下载前端资源、生成 `.env` / `lunaconn.yaml`、
生成 systemd / Windows 自启动脚本，并在安装后执行启动自检。重复运行会进入更新模式，
保留 JWT 密钥、子机 `node_id` 和 PSK。

完整参数、服务管理与故障排查见 [docs/installer.md](docs/installer.md)。

## 快速开始

```bash
# Windows
scripts\start.bat

# Linux / macOS
bash scripts/start.sh
```

首次启动会：自动创建 `.venv` 并安装依赖 → 下载前端静态资源 → 启动面板。
打开 <http://127.0.0.1:8818>，完成初始化/登录。

### 1. 演示实例

总览/实例页直接打开 `kind=mock` 实例的远程桌面，验证帧流与输入链路。

### 2. 接入真实子机

1. 在实例页创建真实实例（Windows 或 Linux/xrdp），填写 RDP 用户名、密码、
   分辨率，以及 SSH 端口（默认 22）。
2. 在 **LunaConn** 页点「添加 LunaConn 节点」：
   - `node_id`：与子机配置 `node.id` 一致；
   - 端点：`子机IP:17890`；
   - PSK：与子机配置一致（建议 32 字节随机）；
   - 传输：UDP/TCP（默认先 UDP）；
   - 关联实例：选择刚创建的实例。
3. 在子机复制 [lunaconn.yaml.example](lunaconn.yaml.example) 为 `lunaconn.yaml`，
   填入相同 `node.id`、面板地址、PSK，以及 SSH/RDP/文件根目录配置：

   ```bash
   python agents/lunaconn_agent.py --config lunaconn.yaml
   ```

4. peer 变为「已连接」后，服务器行内的远程桌面/SSH/文件按钮即可使用。

> 没有公网 IP 也可以：目标机（或面板）只要有一方可达即可。目标机无公网 IP 时，面板 peer 取消「本机主动拨号」并留空端点，子机 agent 保持 dial: true 主动连面板；服务器的主机字段可以留空。

> 子机也可以主动连面板：agent 的 `dash.endpoints` 指向面板的 `17890`。
> 面板的 `node_id` 在 **LunaConn** 页顶部显示。

## 运行要求

- Python 3.11+（推荐 3.12）
- 子机开放：
  - `17890/tcp+udp`（LunaConn agent 混合业务端口）
  - 本机 RDP（默认 3389）和/或 SSH（默认 22）
- 依赖：`aardwolf`（服务端 RDP）、`pillow`（帧编码）、`asyncssh`（SSH 终端）、
  `PyYAML`（agent 配置）
- 无打包器、无编译步骤；前端为原生 ES Modules

## 目录结构

```text
app/                  FastAPI 后端（api / lchp / connectors / models / security / core）
app/lchp/             LCHP 协议、TCP/UDP carrier、Supervisor、服务、LunaDash 运行时
app/connectors/       LunaConn RDP 会话 + 演示桌面
agents/               lunaconn_agent.py（子机 agent）
static/               前端：LunaConn 网络/文件/SSH/远程桌面
scripts/              start.* / test_lchp.py / test_lunaconn.py / test_installer.py / e2e_*.py
install.py            交互式安装器入口（server / client）
installer/            安装器实现（cli / ui / server / client / service_assets）
requirements-agent.txt 子机最小依赖：cryptography / PyYAML / psutil
deploy/               安装器生成的自启动与服务脚本（不入库）
docs/                 lunaconn.md / lunaconn-hybrid-protocol.md / installer.md
data/                 运行时状态（SQLite + 加密凭据库 + lunaconn-node.json），不入库
```

## 配置（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `LUNADASH_HOST` | `127.0.0.1` | Web 监听地址 |
| `LUNADASH_PORT` | `8818` | Web 监听端口 |
| `LUNADASH_HOME` | `<repo>/data` | 数据目录（db + vault + node 身份） |
| `LUNADASH_JWT_SECRET` | 开发默认值 | 生产环境务必覆盖 |
| `LUNADASH_MASTER_PASSWORD` | 空 | 设置后启动时自动解锁凭据库 |
| `LUNADASH_METRIC_INTERVAL` | `2` | mock 指标采样间隔（秒） |
| `LUNADASH_RING_SECONDS` | `1800` | 实时环形缓冲时长（秒） |
| `LUNADASH_LCHP_HOST` | `0.0.0.0` | LCHP 监听地址 |
| `LUNADASH_LCHP_PORT` | `17890` | LCHP 混合业务端口（TCP/UDP 同号） |
| `LUNADASH_LCHP_RETRY` | `10` | peer 默认重试间隔（秒） |
| `LUNADASH_LCHP_ENABLED` | `1` | 是否启动 LCHP 运行时 |
| `LUNADASH_ENV_FILE` | `<repo>/.env` | 环境变量文件路径；文件不存在则忽略 |

> `.env` 由 `python install.py server` 生成，启动时自动加载；已存在的真实环境变量优先。

## 安全模型

- 面板与子机之间使用每 peer 独立 PSK + HMAC-SHA256 双向认证；数据帧
  AES-256-GCM 加密，64-bit 重放窗口，CRC32C 完整性校验。
- RDP/SSH 密码只在主密码解锁凭据库后解密；API 永不回显密码。
- 凭据库锁定时 LCHP 连接全部关闭，解锁后自动重建。
- RDP 服务端证书通常是内网自签名证书，默认 `rdp_ignore_cert=true` 接受；
  关闭后走正常证书校验。
- 文件服务只允许 agent 配置的 `file_roots`；写操作默认仅管理员 API 可调用。
- 建议把 `17890` 限制在管理网/VPN；公网部署需在 TLS/防火墙/反向代理之后。

## 测试

```bash
# 安装器（dotenv/配置生成/dry-run/更新）
.venv\Scripts\python.exe scripts\test_installer.py

# 协议/传输/服务（无需数据库）
.venv\Scripts\python.exe scripts\test_lchp.py

# 隔离实例（演示 LunaConn + 面板）
$env:LUNADASH_HOME = "work/data-lunaconn-test"
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8899
.venv\Scripts\python.exe scripts\test_lunaconn.py --port 8899

# 新库全量 smoke（另起一个空 LUNADASH_HOME）
$env:LUNADASH_E2E_BASE = "http://127.0.0.1:8899"
.venv\Scripts\python.exe scripts\e2e_smoke.py

# 真实 RDP 目标（需要子机 agent + peer）
.venv\Scripts\python.exe scripts\e2e_lunaconn_real.py --host 192.168.2.x \
  --user admin --password '***' --peer-node-id <agent-node-id> \
  --peer-endpoint 192.168.2.x:17890 --peer-psk '<psk>'
```

`scripts/test_lchp.py` 覆盖：TCP/UDP 双向握手、50 KiB 分片、22% 双向丢包恢复、
晚启动 peer 重试、文件读写/越界拒绝、RDP loopback 字节转发、无公网 IP 反向拨号、错误 PSK 拒绝。
`scripts/test_lunaconn.py` 覆盖 46 项面板/WebSocket 契约；`scripts/e2e_smoke.py`
覆盖 26 项初始化/大盘/RBAC/实例 CRUD/凭据库。

## 里程碑

- [x] M0：初始化/解锁/登录、两级权限、mock 大盘
- [x] M1：实例浏览、用户/授权、凭据库
- [x] v2：LunaConn 内置远程桌面（真实 RDP + 演示桌面）
- [x] v3：LCHP 混合端口、双向建连、多流、UDP 可靠层、状态/SSH/文件、peer UI
- [x] 安装器：`install.py` 交互式 server/client、`.env` 自动加载、systemd/Windows 自启动
- [ ] 后续：XOR FEC、大文件分片、完整 xterm 仿真、告警/审计
