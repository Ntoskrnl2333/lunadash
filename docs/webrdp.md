# WebRDP 连接器设计（v2）

> 状态：**已实施并验证**（真实 RDP + 内置演示）。本文是 v2 连接器与前后端协议的唯一契约。
> 旧版 SSH / WinRM / Docker / TCP 探测连接器全部移除，`connector` 只允许 `webrdp`。

## 1. 范围

- 面板只保留一个**专用连接器**：`webrdp`。它用服务端 RDP 客户端（aardwolf）
  连接目标 Windows / xrdp 主机的 3389，把桌面帧通过 WebSocket 推给浏览器，
  浏览器把鼠标/键盘事件回传。浏览器不直接 speak RDP，因此无需 Guacamole、
  guacd、FreeRDP 或浏览器插件。
- 删除 `app/connectors/ssh.py`、`app/api/terminal.py`（mock shell）、
  `static/js/views/terminal.js`、xterm 依赖、`asyncssh`、SSH 私钥/认证方式字段。
- `kind=mock` 保留为**演示实例**（不是连接器）：它们同样走 `webrdp`，由内置
  演示桌面提供帧流，便于无真实 RDP 目标时验证 UI 与协议。
- 一个面板进程同一时刻最多一个 WebRDP 会话/实例（Windows 单会话限制），
  全局最多 `MAX_SESSIONS`（默认 8）个会话。

## 2. 数据模型

`servers` 表新增/使用：

| 字段 | 默认 | 说明 |
|---|---|---|
| `connector` | `webrdp` | 只允许 `webrdp` |
| `host` | `""` | RDP 主机/IP |
| `port` | `3389` | RDP 端口 |
| `rdp_username` | `Administrator` | RDP 用户名（本地或域账号） |
| `rdp_domain` | `""` | 域；本地账号留空 |
| `password_enc` | `NULL` | Fernet 加密的 RDP 密码（vault 解锁才可读写） |
| `rdp_width` | `1280` | 会话桌面宽（640–1920，4 的倍数） |
| `rdp_height` | `800` | 会话桌面高（480–1200，4 的倍数） |
| `rdp_ignore_cert` | `true` | 接受自签名 RDP 证书（内网信任模型） |
| `kind` | `windows` | `windows` / `linux`（xrdp）/ `mock`（演示） |

旧列 `ssh_username`、`auth_type`、`private_key_enc` 保留在 SQLite 中以避免破坏
旧库，但不再出现在 API/UI，也不再被读取。旧行迁移：`connector -> webrdp`，
`port 22 -> 3389`，`rdp_username <- ssh_username`（若非空）。

## 3. 连接器接口

`app/connectors/base.py`：

```python
@dataclass(slots=True)
class SessionOptions:
    width: int = 1280
    height: int = 800
    jpeg_quality: int = 72
    target_fps: int = 12
    ignore_cert: bool = True

@dataclass(slots=True)
class Frame:
    x: int; y: int; width: int; height: int
    fmt: int      # 1 = JPEG, 2 = PNG
    data: bytes

class ConnectorError(Exception): ...
class Session(Protocol):
    width: int; height: int; mode: str; security: str
    async def next_frame(self, timeout: float) -> Frame | None: ...
    async def pointer(self, action, x, y, button, delta): ...
    async def key(self, code: str, down: bool): ...
    async def text(self, value: str): ...
    async def ctrl_alt_del(self): ...
    async def refresh(self): ...
    async def close(self): ...
```

`app/connectors/__init__.py` 暴露 `CONNECTORS = {"webrdp": WebRDPConnector()}`、
`get_connector(server)`、`open_session(server, options)`、`test_connection(server)`。
接入新协议只能新增专用连接器并显式注册，不再有 SSH 回退。

## 4. WebSocket 协议

端点：`GET /ws/servers/{server_id}/webrdp`（无 API 前缀）。

认证：`ld_token` cookie（同 HTTP）。关闭码：

| code | 含义 |
|---|---|
| 4400 | 请求格式/参数错误 |
| 4401 | 未登录或 token 过期 |
| 4403 | 无权访问该实例 |
| 4404 | 实例不存在 |
| 4423 | 凭据库锁定（`reason="vault_locked"`） |
| 4429 | 该实例已有进行中的会话 |
| 1011 | 上游 RDP/内部错误（先发 `error` 帧） |
| 1000 | 正常结束（先发 `exit` 帧） |

鉴权在 `accept()` 之后进行，保证浏览器能收到自定义关闭码。

### 4.1 服务端 -> 客户端

文本控制帧：

```json
{"type":"status","phase":"connecting","message":"正在建立 RDP 会话…"}
{"type":"ready","mode":"rdp","security":"nla|null","width":1280,"height":800,
 "server":{"id":1,"name":"win-01","host":"10.0.0.7","port":3389},"fps":12}
{"type":"stats","fps":11.8,"kbps":420.5,"frames":123,"bytes":998877}
{"type":"error","message":"RDP 认证失败：用户名或密码错误"}
{"type":"exit","code":0,"reason":"remote_closed"}
{"type":"pong","t":1699999999}
{"type":"clipboard","text":"..."}
```

二进制帧（服务器 -> 客户端）为小端头 + 编码图片：

```
offset 0  uint8   version/type = 0x01
offset 1  uint8   format: 1=JPEG, 2=PNG
offset 2  uint16  x
offset 4  uint16  y
offset 6  uint16  width
offset 8  uint16  height
offset 10 ...     encoded image bytes
```

客户端把图片画到 `(x, y)`。首帧是整屏；后续是脏矩形。客户端可随时发
`refresh` 请求整屏重发（用于丢帧/重连/分辨率切换）。

### 4.2 客户端 -> 服务端

```json
{"type":"mouse","action":"move","x":100,"y":200}
{"type":"mouse","action":"down","button":"left","x":100,"y":200}
{"type":"mouse","action":"up","button":"left","x":100,"y":200}
{"type":"mouse","action":"wheel","button":"down","delta":120,"x":100,"y":200}
{"type":"key","code":"KeyA","down":true}
{"type":"key","code":"ControlLeft","down":false}
{"type":"text","text":"你好，RDP"}
{"type":"ctrlaltdel"}
{"type":"refresh"}
{"type":"quality","jpeg":72}
{"type":"ping","t":1699999999}
```

`code` 使用浏览器 `KeyboardEvent.code`（物理键位），服务端映射为 RDP
scan code；这样不依赖浏览器键盘布局。`text` 用于软键盘/输入法/粘贴文本，
服务端通过 Unicode 键盘事件注入。

## 5. 服务端实现要点

- 每个会话：aardwolf `RDPConnection` + 自有 PIL RGB 帧缓冲。
- 消费 `connection.ext_out_queue` 的 `RDP_VIDEO` 矩形，`paste` 到帧缓冲并合并
  脏矩形；发送循环以 `target_fps` 节流，把脏矩形 union 裁剪、编码（小区域 PNG，
  大区域 JPEG q=72）后推送。
- 首发在收到第一块 bitmap 后延迟 ~250ms 聚合，再发送整屏，避免首屏半黑。
- 密码只在 vault 解锁时解密；`test_connection` 做完整 RDP 连接并等首帧，
  返回真实认证/协议错误（例如 `0xc000006d` -> 用户名或密码错误）。
- 关闭时 `terminate()`，并清理会话注册表；连接/编码失败只关闭当前会话，
  不影响面板进程。
- 会话分辨率固定为实例配置的 `rdp_width × rdp_height`，浏览器侧只做缩放，
  避免 aardwolf 不支持的动态桌面重协商。

## 6. 演示桌面（kind=mock）

`DemoDesktopSession` 生成 1024×640 的假 Windows 桌面：壁纸、任务栏、时钟、
“WebRDP 演示”窗口、鼠标位置、点击提示、键盘输入回显。它实现同一个 Session
接口和同一套帧协议，因此前后端可零真实目标跑通。演示实例不读取/保存密码，
`test` 直接返回成功。

## 7. 测试

- `scripts/test_webrdp.py`：隔离实例上跑 HTTP 初始化/登录、创建 WebRDP 实例、
  WebSocket ready + 二进制帧、鼠标/键盘/文本输入、refresh、未认证 4401、
  凭据库锁定 4423、会话冲突 4429。
- `scripts/e2e_webrdp_real.py`：对真实 RDP 目标做连接/首帧/输入冒烟测试，
  参数 `--host --port --user --password [--domain]`。
- VMware 测试目标由 `scripts/vm_lab/` 下的脚本管理，任何时刻只运行一台 VM，
  memsize 不超过 4096 MB。

## 8. 验证记录（2026-11）

- `scripts/test_webrdp.py`：隔离实例 **33/33**（含 quality 消息、4401/4423/4429、
  demo 帧解码、输入、ping/pong）。
- `scripts/e2e_smoke.py`：全新实例 **26/26**（初始化/大盘/RBAC/实例 CRUD/凭据库）。
- 真实 Windows 10 Pro VM（VMware，1280×800，NLA）：面板 `POST /test` 返回
  `ok=true, security=nla, latency≈1.3s`；WebSocket 收到 1280×800 JPEG 帧；
  通过 WebRDP 鼠标点击完成 Windows 首次登录的 OOBE 页面，随后在浏览器中看到
  完整桌面（[截图](assets/webrdp-real-win10.png)）。
- 前端 headless Chrome：登录 → 实例页 → 打开远程桌面 → canvas 1280×800 →
  真实桌面画面/状态栏 FPS/码率/延迟均正常；演示实例的点击测试按钮也验证了
  输入回传（点击次数 +1）。
