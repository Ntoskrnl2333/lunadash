# LunaConn 设计（v3：LCHP 混合业务端口）

> 状态：**已实现并验证**。LunaDash 与 LunaConn 之间只保留一个混合业务端口
> `17890/TCP+UDP`，RDP、SSH、文件、状态、控制全部走 LCHP 多流。
> 旧的多连接器、`connector` 字段、直连目标 3389 的旁路均已移除。
> 协议细节见 [lunaconn-hybrid-protocol.md](lunaconn-hybrid-protocol.md)。

## 1. 总体结构

```text
LunaDash（控制机）                           LunaConn（子机 / Agent）
┌──────────────────────────┐  17890/tcp+udp  ┌──────────────────────────┐
│ LunaRuntime              │◀──────────────▶│ PeerSupervisor           │
│  ├─ PeerSupervisor       │                 │  ├─ status sampler       │
│  ├─ status → metric store│   LCHP streams  │  ├─ ssh proxy :22        │
│  ├─ RDP loopback tunnel  │                 │  ├─ rdp proxy :3389      │
│  ├─ SSH AsyncSSH client  │                 │  └─ file RPC (白名单)    │
│  └─ file RPC client      │                 │                          │
└──────────────────────────┘                 └──────────────────────────┘
```

- 双方运行同一套 `PeerSupervisor`，都能 accept 和 dial，因此控制机可以主动连
  子机，子机也可以主动连控制机。
- 每个 peer 每 `retry_interval`（默认 10 秒，可配置）检查一次；未连接就按
  `transports` 顺序拨号（默认 UDP 优先，失败回退 TCP）。
- 同时拨号产生的重复连接通过握手 session_id 去重，保留确定的一条。
- 连接断开后所有 stream 关闭，Supervisor 回到重试状态。

## 2. 节点与 peer

### 2.1 LunaDash

- 首次启动生成 `data/lunaconn-node.json`：`node_id / name / role=dash`。
- 在面板 **LunaConn** 页添加 peer：`node_id`、端点、UDP/TCP、PSK、服务、
  重试间隔、关联实例。
- PSK 用主密码凭据库加密保存；凭据库锁定时 peer 停止连接，解锁后自动恢复。
- peer 与实例一对一（`luna_peers.server_id`）；真实实例必须绑定 peer 才能
  打开 RDP/SSH/文件。

### 2.2 LunaConn agent

- 配置模板：[lunaconn.yaml.example](../lunaconn.yaml.example)。
- 启动：

  ```bash
  python agents/lunaconn_agent.py --config lunaconn.yaml
  ```

- `node.id` 必须与面板中的 peer `node_id` 一致，PSK 也一致。
- agent 默认提供 `control/status/ssh/rdp/file`；可用 `services.enabled` 关闭。
- `file_roots` 为空时 file 服务不注册；非空时只允许这些根目录内的路径。

### 2.3 没有公网 IP 时

LCHP 不要求双方都有公网 IP，只要**至少有一方**能被对方访问：

| 场景 | LunaDash peer | 子机 dash 配置 | 谁发起 |
|---|---|---|---|
| 子机无公网 IP | dial: false，端点可空 | dial: true + 面板可达端点 | 子机主动拨面板 |
| 面板无公网 IP | dial: true + 子机可达端点 | dial: false，端点可空 | 面板主动拨子机 |
| 双方都有公网 IP | dial: true + 端点 | dial: true + 端点 | 双方都拨，按连接键去重 |
| 双方都无公网 IP 且不在同一内网 | 无法直连 | 无法直连 | 需要中继/VPN（v1 不做） |

- 面板 peer 编辑框里的「本机主动拨号」取消后，端点可以留空，状态显示**仅入站**。
- 子机有公网 IP、面板没有时：子机配置 dial: false，由面板主动连子机。
- 目标服务器本身不需要公网 IP；servers.host 可以留空，RDP/SSH 由 agent 在目标机本地转发。

## 3. 传输与协议

### 3.1 LCHP 帧

TCP 帧：`len:u32 | type:u8 | flags:u8 | payload | crc32c:u32`。
UDP 包：固定头（magic/version/flags/conn_id/seq/ack/ack_bitmap/frame
type/frag index/count/payload_len/crc）+ payload，单包 ≤ 1200 字节。

- 帧类型：`HELLO/AUTH/READY/REJECT`、`OPEN/OPEN_ACK/OPEN_ERR/DATA/WINDOW/
  FIN/RST/PING/PONG/GOAWAY`。
- 握手：双方 HELLO → HMAC-SHA256 AUTH → READY；HKDF 派生双向 AES-256-GCM
  密钥；之后所有多流帧载荷加密并带 64-bit 重放窗口。
- UDP 可靠性：48-bit 序号、64-bit SACK、RTO 重传、快速重传、AIMD 窗口、
  MTU 分片、按序号重排。v1 未启用 XOR FEC（协议保留标志）。
- 多流：32-bit stream id，高 bit 标识发起方；每流 256 KiB 信用窗口；
  控制/状态优先，文件/画面互不阻塞。

### 3.2 服务

| 服务 | LunaConn 侧 | LunaDash 侧 |
|---|---|---|
| `control` | 返回节点信息、响应 ping | peer 测试 |
| `status` | 每 5 秒推送 CPU/内存/磁盘/网络/主机信息 | 写入 metric store 与 `servers` 行 |
| `ssh` | 代理 `127.0.0.1:22` | AsyncSSH 客户端 + 浏览器终端 |
| `rdp` | 代理 `127.0.0.1:3389` | 随机 loopback listener 接 aardwolf |
| `file` | 根目录白名单 RPC | 文件页/下载/上传 API |

## 4. 面板与 API

- 页面：**LunaConn**（peer/网络状态、添加/编辑/测试/删除）、实例行内的
  **SSH 终端**、**文件管理**、**远程桌面**。
- API：
  - `GET /api/lunaconn/status`
  - `GET/POST/PATCH/DELETE /api/lunaconn/peers`
  - `POST /api/lunaconn/peers/{id}/test`
  - `WS /ws/servers/{id}/ssh`
  - `GET /api/servers/{id}/files`、`/files/roots`、`/files/download`、
    `POST /api/servers/{id}/files`
- WebSocket RDP 端点不变：`WS /ws/servers/{id}/lunaconn`。浏览器仍只接收
  JPEG/PNG 脏矩形，不需要知道 RDP 已被隧道化。

## 5. 数据与迁移

- `luna_peers`：`node_id, name, endpoints_json, transports_json, psk_enc,
  services_json, retry_interval, enabled, server_id`。
- `servers.ssh_port`：SSH 默认 22；RDP 端口仍在 `servers.port`。
- 旧库自动迁移：删除 `connector`、`ssh_username`、`auth_type`、
  `private_key_enc`，补齐 `ssh_port`，保留现有实例与授权。
- `kind=mock` 仍是内置演示桌面，不占用真实网络；真实实例走 peer 隧道。

## 6. 安全

- PSK 每 peer 独立，至少 8 字符（建议 32 字节随机）；只用于握手，不直接
  当会话密钥；握手 HMAC 常量时间比较。
- 所有多流帧 AES-256-GCM 加密；64-bit 重放窗口；CRC32C 校验。
- 服务级 ACL：peer 配置的 `services` 之外的服务在 OPEN 时拒绝。
- 文件路径 `resolve()` + 根目录白名单，拒绝 `..`/符号链接逃逸；写操作
  默认仅管理员 API 可调用。
- RDP/SSH 只允许 agent 配置的本地端口；密码只在凭据库解锁时解密。
- 建议把 `17890` 限制在管理网/VPN；公网部署需在 TLS/防火墙后。

## 7. 测试

```bash
# 协议/传输/服务（无需数据库）
.venv\Scripts\python.exe scripts\test_lchp.py

# 面板 + 演示实例 WebSocket
$env:LUNADASH_HOME = "work/data-lunaconn-test"
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8899
.venv\Scripts\python.exe scripts\test_lunaconn.py --port 8899

# 新库全量 smoke
$env:LUNADASH_E2E_BASE = "http://127.0.0.1:8899"
.venv\Scripts\python.exe scripts\e2e_smoke.py
```

`test_lchp.py` 覆盖：TCP/UDP 双向握手、50 KiB 分片、22% 双向丢包恢复、
晚启动 peer 重试、文件读写/越界拒绝、RDP loopback 字节转发、无公网 IP 反向拨号、错误 PSK 拒绝。
本机双进程实测还覆盖了：UDP 状态上报进入大盘、文件 API、SSH WebSocket
终端（AsyncSSH over socketpair）、凭据库锁定断开/解锁重连。

## 8. 已知边界

- XOR FEC 预留未启用；当前依赖 ARQ + SACK。
- 文件 RPC 单请求上限 8 MiB（UI 上传 6 MiB）；大文件分片传输未做。
- SSH 终端是基础 ANSI-strip 终端，不是完整 xterm 仿真；凭据复用实例的
  RDP 用户名/密码和 `ssh_port`。
- 公网 NAT 打洞/中继不在 v1 范围；UDP 不可达时回退 TCP。

## 9. 子机部署

Linux systemd 示例：

`ini
[Unit]
Description=LunaConn agent
After=network-online.target

[Service]
WorkingDirectory=/opt/lunadash
ExecStart=/opt/lunadash/.venv/bin/python /opt/lunadash/agents/lunaconn_agent.py --config /etc/lunaconn.yaml
Restart=always
RestartSec=5
User=lunadash

[Install]
WantedBy=multi-user.target
`

Windows 可用 NSSM：

`at
nssm install LunaConnAgent C:\\lunadash\\.venv\\Scripts\\python.exe
nssm set LunaConnAgent AppParameters agents\\lunaconn_agent.py --config lunaconn.yaml
nssm set LunaConnAgent AppDirectory C:\\lunadash
nssm start LunaConnAgent
`

防火墙只需放行 17890/tcp 与 17890/udp；RDP/SSH 端口不需要对面板开放。
