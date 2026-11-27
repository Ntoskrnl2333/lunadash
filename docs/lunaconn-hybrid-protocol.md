# LunaConn 混合业务端口协议（LCHP v1）设计

> 状态：**v1 已实现并通过 loopback/丢包/双进程/真实 agent 验证**。
> 目标是用一个 TCP/UDP 业务端口承载 LunaDash 与 LunaConn 之间的全部数据：
> SSH、RDP、文件管理、状态监控和控制消息。
>
> 实现位置：`app/lchp/`（协议、TCP/UDP carrier、握手、多流、Supervisor、
> 服务）、`agents/lunaconn_agent.py`（子机 agent）、`app/lchp/runtime.py`
> （LunaDash 侧运行时）、`static/js/views/peers.js` / `files.js` / `ssh.js`。

## 1. 目标与边界

### 目标

- **单一混合业务端口**：默认 `17890`，同一端口号同时提供 TCP 和 UDP。
- **双向建连**：LunaDash 可以主动连 LunaConn，LunaConn 也可以主动连 LunaDash；
  TCP 下两个方向都支持，UDP 下双方都可发握手。
- **应用层多流**：一条连接内并发 SSH、RDP、文件、状态、控制等多条逻辑流，
  互不阻塞，带优先级和流量控制。
- **可靠与校验**：帧级 CRC32C；UDP 上带序号、ACK/SACK、重传、可选 XOR FEC。
- **自动重连**：LunaDash 与 LunaConn 每 `retry_interval`（默认 10 秒，可配置）
  对“应当连接但尚未连上”的 peer 发起一次连接尝试。
- **服务端/客户端对称**：协议不把某一方写死为 server；建连方向只影响握手顺序，
  不影响谁可以开流、谁可以请求业务。
- **安全**：peer 级 PSK 互认证、可选 AEAD 加密、防重放、按服务授权。

### 非目标（v1）

- 不做公网 DHT/中继/打洞协调服务器；UDP 打洞只做双方直连，失败回退 TCP。
- 不做跨 peer 的路由转发（A→B→C 中继）作为默认行为。
- 不做完整的 QUIC 兼容；LCHP 是自定义应用协议。
- 不保留旧的多连接器、`connector` 字段或直连 3389 的旁路。

## 2. 角色与拓扑

```text
LunaDash（控制机）                         LunaConn（子机 / Agent）
┌─────────────────────┐   混合端口 17890   ┌─────────────────────┐
│ PeerSupervisor      │◀──── TCP/UDP ────▶│ PeerSupervisor      │
│  ├─ RDP service     │                    │  ├─ RDP proxy :3389 │
│  ├─ SSH service     │   多路复用流       │  ├─ SSH proxy :22   │
│  ├─ File service    │                    │  ├─ File service    │
│  └─ Status store    │                    │  └─ Status sampler  │
└─────────────────────┘                    └─────────────────────┘
```

- `LunaDash` 和 `LunaConn` 是同一套 `lunaconn` 运行时的两种部署形态；两者都能
  accept 和 dial。
- 一个节点可配置多个 peer；每个 peer 一条逻辑连接（多条物理连接会被去重）。
- `kind=mock` 演示实例在进程内启动一个 loopback peer，不需要真实网络。

## 3. 节点身份、Peer 配置与信任

### 3.1 节点身份

```text
node_id:  UUIDv4（持久化，首次启动生成）
node_name: 可读名
role:     dash | conn | hybrid
```

### 3.2 Peer 配置（两端结构相同）

```yaml
peers:
  - node_id: "8f0c…"
    name: "win10-lab"
    endpoints: ["192.168.52.132:17890"]
    transports: ["tcp", "udp"]   # 顺序即优先级
    psk: "<32+ bytes>"           # 或 psk_file
    services: ["status", "rdp", "ssh", "file"]
    retry_interval: 10           # 秒，可全局/单 peer 覆盖
    connect_timeout: 8
    keepalive: 5
    enabled: true
    dial: true          # false = 只接受对方拨入（本机无公网 IP）
```

`dial: false` 时端点可以留空，由对端主动拨入；这是没有公网 IP 的部署方式。
LunaDash 侧 peer 配置可来自数据库/环境变量；LunaConn 侧来自本地配置文件
`lunaconn.yaml`。两端都维护“应该连接”的 peer 集合。

### 3.3 信任与密钥

- 默认 **PSK + HMAC-SHA256** 双向认证；PSK 只用于握手，不直接当会话密钥。
- 握手 transcript 经 `HKDF-SHA256` 派生 `c2s` / `s2c` 会话密钥。
- 所有数据帧可选 **AEAD（AES-256-GCM 或 ChaCha20-Poly1305）**；默认开启。
- 每个方向独立 64-bit 序号，接收端维护 64 位重放窗口。
- 后续可扩展 Ed25519 证书模式；v1 不引入 CA。

## 4. 握手（与传输无关）

TCP 上握手消息作为带 CRC 的帧发送；UDP 上作为可重传的握手包发送。双方都发送
`HELLO`，谁先连上不影响业务方向。

```text
A → B: HELLO(version, node_id, role, nonce_a, caps, transport, timestamp)
B → A: HELLO(version, node_id, role, nonce_b, caps, transport, timestamp)
A → B: AUTH(hmac(transcript_a, psk), feature_list)
B → A: AUTH(hmac(transcript_b, psk), feature_list)
A/B : READY(session_id, chosen_caps, stream_limits, heartbeat, reverse_dial_ok)
```

- 握手失败返回 `REJECT(code, reason)`，不泄露 PSK。
- 连接键为 `(发起拨号的 node_id, 排序后的 nonce)`；双方按字典序保留较小键。
  另一条连接在没有活跃流时关闭；有流时等流结束再关闭，避免双拨竞争。
- `reverse_dial_ok` 用于一方只能出站/NAT 受限时请求对方拨回；两端的 supervisor
  本身也会重试，因此这不是唯一恢复手段。
- 握手超时：TCP 8 秒；UDP 每个重传轮 1 秒，最多 8 轮。

## 5. 帧格式

### 5.1 TCP 链路

```text
+--------+--------+----------------+----------------+--------+
| len:u32| type:u8| header_flags:u8| payload...     | crc32c |
+--------+--------+----------------+----------------+--------+
```

- `len` 包含 type/flags/payload/crc，最大 64 KiB。
- `type`：`HELLO/AUTH/READY/REJECT/OPEN/DATA/WINDOW/FIN/RST/PING/PONG/GOAWAY`。
- `crc32c` 覆盖 len 之后到 payload 的全部字节；校验失败直接关闭连接并记录审计。
- TCP 本身可靠；CRC 只做应用层完整性/错误检测。

### 5.2 UDP 链路

```text
magic:u16 version:u8 flags:u8
conn_id:u64
packet_no:u48  ack_no:u48
ack_bitmap:u64
frame_type:u8  frag_index:u8  frag_count:u8  reserved:u8
payload_len:u16  crc32c:u32
payload[payload_len]
```

- 每个 UDP 包 ≤ 1200 字节，避免 IP 分片。
- `flags`：`SYN/ACK/PSH/FIN/RST/FEC/ENCRYPTED`。
- `packet_no` 用于重传/去重，`ack_no + ack_bitmap` 做 SACK。
- 应用帧（OPEN/DATA/WINDOW/…）被切成 UDP 包；重组按 `stream_id + frame_seq`。
- 握手阶段使用独立 `conn_id`（随机 nonce），`READY` 后固定。

## 6. 可靠 UDP（ARQ + FEC）

UDP 不是简单“能发就行”，v1 实现一个轻量 KCP/QUIC 风格可靠层：

- **ACK 语义**：本实现 `ack` 是接收端下一个期望包号；`ack_bitmap` 的 bit i 表示 `ack+i` 已收到。
- **发送窗口**：初始 32 包；每收到有效 ACK 增长，丢包时减半。
- **RTO**：初始 200ms，按 RTT 平滑估计；超时重传。
- **快速重传**：连续 3 个 SACK 空洞立即重传。
- **乱序缓存**：接收端按 `conn_id + packet_no` 排序后交给复用层。
- **重复包**：直接丢弃并回 ACK，保证幂等。
- **FEC（v1 预留）**：协议保留 `F_FEC` 标志；v1 默认只启用 ARQ + SACK 重传，
  不生成奇偶包，避免在未充分验证前改变拥塞行为。ARQ 已通过 22% 双向丢包测试。
- **拥塞控制**：简单 AIMD；不做 BBR。
- **心跳**：无数据 5 秒发 PING；12.5 秒无任何入站数据判死（可由 peer `keepalive` 覆盖）。

TCP 链路不需要 ARQ，但复用层/帧格式与 UDP 完全一致。

## 7. 应用层多流

### 7.1 帧类型

| 帧 | 作用 |
|---|---|
| `OPEN(stream_id, service, metadata)` | 任一方开流；service 为 `ssh/rdp/file/status/control` |
| `DATA(stream_id, seq, payload)` | 双向字节流 |
| `WINDOW(stream_id, credit)` | 信用式流控 |
| `FIN(stream_id)` | 半关闭 |
| `RST(stream_id, code)` | 异常关闭 |
| `PING/PONG` | 保活/RTT |
| `GOAWAY(code)` | 优雅关闭整条连接 |
| `REVERSE_DIAL` | 请求对端主动拨回（可选） |

### 7.2 Stream ID

- 32-bit；最高 bit 表示发起方（`0`=node_id 较小方，`1`=另一方），低 31 bit 自增。
- 保证双方同时开流也不冲突。
- 每条 stream 有独立接收窗口（默认 256 KiB）、优先级、服务上下文。

### 7.3 复用与公平性

- 单连接内多流并发；控制/状态优先，SSH/RDP 次之，文件最后。
- 每流信用窗口，发送方不得超过；窗口更新由接收方按消费速率发送。
- 单帧 ≤ 64 KiB；大文件/大屏幕帧分片到 `DATA` 帧。
- 服务 handler 只能拿到自己的流，不接触底层 transport。

## 8. 连接管理器与 10 秒重试

两侧共用 `PeerSupervisor`：

```text
IDLE ──tick/desired──▶ DIALING ──ok──▶ HANDSHAKE ──ok──▶ CONNECTED
  ▲                         │失败                    │断开
  └──────── NEXT_TICK ◀──────┴────────────────────────┘
```

- tick 周期：`retry_interval`，默认 10 秒，支持全局和单 peer 覆盖。
- 每次 tick 对每个 `desired && !connected && !dialing` 的 peer 发起一次连接，
  按 `transports` 顺序尝试（UDP 可先试，失败再 TCP）。
- 加 ±10% 抖动，避免多节点同时重连风暴。
- 收到 inbound 连接立即取消同 peer 的 outbound dial。
- 失败记录 `last_error/last_attempt/next_attempt`，通过 API/UI 可观测。
- 连接断开：关闭所有 stream，回到 `IDLE`，下一个 tick 重试。
- 同一 peer 同时有 inbound/outbound 两条连接时按握手去重，只保留一条。

## 9. 上层业务

所有业务都通过 `OPEN(service, metadata)` 建立，不再有旁路端口。

### 9.1 `control`

- 握手、keepalive、reverse dial、能力协商、peer 状态。
- 不承载用户数据。

### 9.2 `status`

- LunaConn 每 `status_interval`（默认 5 秒）推送：
  ```json
  {"cpu": 12.3, "mem": 41.2, "disk": 63.0, "net_rx": 1.2, "net_tx": 0.8,
   "os": "...", "hostname": "...", "ts": 1710000000}
  ```
- LunaDash 写入现有 metric store，驱动大盘/告警。
- 也支持 `GET_STATUS` 请求/响应，便于即时刷新。

### 9.3 `ssh`

- LunaDash 打开 `ssh` 流，LunaConn 连接本机 `127.0.0.1:22` 并双向拷贝字节。
- 浏览器通过 `wss://…/ws/servers/{id}/ssh` 接入；服务端把 WebSocket 输入映射到
  SSH 流，输出映射回浏览器。
- 凭据仍由 LunaConn 本地 sshd 处理（密码/密钥在目标侧），LunaDash 只做字节转发；
  如后续做 SSH 客户端，可在 LunaConn 服务内实现。

### 9.4 `rdp`

- LunaDash 打开 `rdp` 流，LunaConn 连接本机 `127.0.0.1:3389` 并双向拷贝。
- 现有 aardwolf RDP 客户端不再直接连目标 IP：LunaDash 内部建一个 loopback
  TCP listener（随机端口），`RDPDesktopSession` 连这个 listener，listener 把字节
  灌入 `rdp` 流。这样 RDP 帧、剪贴板、音频都统一走混合端口。
- 浏览器仍使用现有 canvas 查看器，不需要知道隧道实现。

### 9.5 `file`

- 基于同一 stream 的请求/响应 RPC（长度前缀 JSON 或 CBOR）：
  `list/stat/read/write/delete/rename/mkdir`。
- LunaConn 配置允许根目录白名单；拒绝 `..`、符号链接逃逸和越权路径。
- LunaDash 提供 `/api/servers/{id}/files` 与前端文件页；大文件用流式 `DATA`，
  不把整文件读入内存。

## 10. 安全与审计

- PSK 每 peer 独立；PSK 存 vault（LunaDash）或本地文件（LunaConn），不写日志。
- 握手常量时间比较；失败限速。
- AEAD 全部数据帧；重放窗口；CRC 校验失败计数。
- 服务级 ACL：peer 只能打开配置允许的 service。
- 文件服务根目录限制；RDP/SSH 只允许配置允许的本地端口。
- 审计：连接/断开/认证失败/开流/文件写/执行命令。

## 11. 持久化与接口

### LunaDash

- 新表 `luna_peers`：`id, node_id, name, endpoints(json), transports(json),
  psk_enc, services(json), retry_interval, enabled, state, last_error, last_seen`
- 已实现 API：
  - `GET/POST/PATCH/DELETE /api/lunaconn/peers`
  - `GET /api/lunaconn/status`
  - `POST /api/lunaconn/peers/{id}/test`（走 control 流）
  - `WS /ws/servers/{id}/ssh`
  - `GET /api/servers/{id}/files`、`GET /api/servers/{id}/files/roots`、
    `GET /api/servers/{id}/files/download`、`POST /api/servers/{id}/files`
- 现有 `servers` 行保留展示/授权；`luna_peers.server_id` 关联 LunaConn。

### LunaConn（Agent）

- 单文件 `agents/lunaconn-agent.py` + `lunaconn.yaml`。
- 系统服务模板：systemd / nssm。
- 本地日志轮转；状态查询走 `status` 流。

## 12. 实施阶段

1. **协议核心**：[x] 帧编解码/CRC32C、HELLO/AUTH/READY、AES-256-GCM 帧加密、
   重放窗口、stream/mux、TCP carrier。
2. **UDP carrier**：[x] 48-bit 序号、64-bit SACK、选择性重传、RTO、AIMD、
   MTU 分片、丢包恢复；[ ] XOR FEC（v1 预留）。
3. **Supervisor**：[x] 双侧拨号、10 秒可配置重试、抖动、去重、状态/指标。
4. **服务框架**：[x] control/status；RDP 走 loopback 隧道。
5. **SSH/file**：[x] SSH WebSocket 终端（AsyncSSH over socketpair）、文件页与
   根目录白名单。
6. **迁移**：[x] LunaDash 直连 3389 改为 peer 隧道；旧 connector 字段已移除；
   demo 仍用内置演示桌面，真实主机必须配置 peer。
7. **测试**：[x] `scripts/test_lchp.py`（26 项：TCP/UDP/丢包/重试/文件/RDP
   隧道/认证拒绝/无公网 IP 反向拨号）、`scripts/test_lunaconn.py`（46 项）、`scripts/e2e_smoke.py`
   （26 项）、本机双进程 agent + 文件 + SSH 实测。

## 13. 已采用默认值

| 项 | 默认值 |
|---|---|
| 端口 | `17890`（TCP/UDP 同号） |
| UDP 可靠性 | 自研 ARQ + SACK + 可选 XOR FEC（非 QUIC） |
| 加密 | 默认 AEAD，PSK 必填 |
| SSH 方式 | LunaConn 代理本机 22 字节流 |
| RDP 方式 | LunaConn 代理本机 3389，LunaDash loopback 接入 |
| 重试 | 10 秒，±10% 抖动，UDP 优先再 TCP |
| 文件范围 | 配置根目录白名单，默认关闭 |

以上默认值已在 v1 采用；修改端口/重试间隔可通过环境变量或 peer 配置覆盖。


