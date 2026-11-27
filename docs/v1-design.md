# lunadash v1 设计定稿

> **v3 变更（LCHP，2026-11）**：SSH / WinRM / Docker 连接器与 xterm 终端已全部
> 移除；RDP、SSH、文件、状态、控制统一走 LunaConn 混合业务端口 17890/TCP+UDP。
> 详见 [lunaconn.md](lunaconn.md) 与 [lunaconn-hybrid-protocol.md](lunaconn-hybrid-protocol.md)。
> 本文保留 v1 历史背景。
>
> **v3 清理**：AWS 风格的实例 ID、规格、可用区、公有 IP 字段及创建表单已删除；
> `servers.host` 可为空，目标机没有公网 IP 时由 LunaConn 反向拨号。

> 来源：/grill-me 四轮需求盘问（2025）。本文档是唯一权威需求基线，开发以此为据。

## 1. 定位

跨平台（面板自身可跑 Windows / Linux）的多服务器管理面板：远程监控大盘、
SSH 终端、文件管理、容器管理、告警、多用户权限。单进程 FastAPI 应用，
无打包器、无编译步骤，源码运行 + 一键启动脚本 + systemd/nssm 服务模板。

## 2. 技术栈（定稿）

- 后端：Python 3.11+，FastAPI + Uvicorn，SQLite（SQLAlchemy），Pydantic v2
- SSH：AsyncSSH / paramiko（终端 WebSocket 会话、远程指令、SFTP 文件）
- Windows：pywinrm（WinRM over HTTP/HTTPS）
- Docker：docker SDK over TCP/TLS 或 SSH context
- 加密：cryptography（Fernet，凭据库主密码派生密钥）
- 采集 agent：Python 单文件（psutil），HTTP/WS 上报；同机内置模拟 agent
- 前端：Bootstrap 5.3 + Bootstrap Icons + ECharts + xterm.js，原生 ES Modules，
  静态文件由 FastAPI 伺服；REST + WebSocket；中文界面，亮/暗主题切换
- 认证：JWT（access + refresh），BCrypt 密码哈希，HttpOnly cookie 存储

## 3. 领域模型

- User：id、username、password_hash、role(admin|operator)、enabled、created_at
- Server：id、name、host、port、kind(linux|windows|mock)、auth 方式、凭据密文、
  授权用户列表（多对多）、标签/分组、enabled、last_seen、online
- CredentialVault：master-key(Fernet) 加密的 SSH 私钥/密码/WinRM 凭据/Docker 凭据
- Container 记录：由 daemon 实时查询，不落库
- AlertRule：server/scope、metric、op、threshold、duration、enabled、webhook
- AlertEvent：触发历史、状态(triggered|recovered)、ack
- AuditLog：谁在何时对哪台服务器做了什么（登录、指令、文件、容器操作）

授权规则（定稿）：
- admin：全部服务器 + 用户/服务器/凭据/告警规则管理
- operator：只能访问被授权（勾选）的服务器，在授权机上拥有完整操作权
- v1 不做功能级细分（只读开关留待 v2）

## 4. 采集架构（>100 台）

目标机上的 **agent** 负责采样上报，面板 **SSH/WinRM 只发管理指令**（不轮询指标）：

- agent 协议：POST /api/agent/push，JSON {host_id, ts, metrics{...}, containers[]}
- agent 心跳：每 5s 上报一次；面板端 `last_seen` > 15s 判定 offline 并触发告警
- 面板侧仅维护最近 ~30min 的环形内存缓冲（每台每指标 360 点），不落历史库
- 真实 agent：`agents/lunadash-agent.py` 单文件（psutil + requests/urllib），
  systemd / nssm 自启模板；Windows 与 Linux 均支持
- 模拟 agent：面板内置线程，为每个 mock 节点按正弦+噪声生成动态指标，
  使大盘/详情/告警全流程可演示

架构预留：采集器接口 `collector.Protocol` 抽象，未来可插拔 agentless / 外部时序库。

## 5. 安全（生产级）

- 首次启动：创建 admin、设置主密码 → 用 scrypt 派生 Fernet key 加密全部远程凭据
- 凭据密文存 SQLite；主密码不落盘；重启后需解锁（CLI 参数 / 解锁页 / 环境变量三种）
- JWT access 15min / refresh 7d，HttpOnly + SameSite=Lax；登录失败限速
- 所有高危操作（执行指令/文件写/容器变更/凭据增删）写 AuditLog
- 面板自身无外网暴露要求时建议内网 + 反向代理 TLS

## 6. 页面与功能清单（v1）

| 页面 | 路由 | 内容 | 深度 |
|---|---|---|---|
| 登录/解锁 | /login, /unlock | 登录、主密码解锁 | 深 |
| 总览大盘 | / | 全部服务器卡片：在线状态、CPU/内存/磁盘/网络迷你图、告警角标 | 深 |
| 服务器列表管理 | /servers | 增删改查、授权用户勾选、分组、连接测试 | 深 |
| 单机详情-概览 | /server/{id} | ECharts 实时曲线（4 项）、系统信息、在线时长 | 深 |
| 单机-进程 | /server/{id}#process | 进程列表、CPU/内存排序、结束进程 | 深（Linux）/ 浅（Windows 列表） |
| 单机-终端 | /server/{id}#terminal | xterm.js + WebSocket SSH 会话（Linux） | 深 |
| 单机-文件 | /server/{id}#files | SFTP 浏览/上传/下载/在线编辑/重命名/删除（Linux） | 深 |
| 单机-容器 | /server/{id}#containers | 容器列表、启停/重启、日志流（Linux docker） | 浅（可演示） |
| 单机-服务 | /server/{id}#services | WinRM：服务启停、进程、事件日志摘要 | 浅 |
| 告警 | /alerts | 规则 CRUD、触发历史、确认、Webhook 测试 | 深 |
| 审计 | /audit | AuditLog 查询过滤 | 深 |
| 设置 | /settings | 用户管理、我的凭据、主题、agent 部署指引 | 深 |

v2（占位路由 + 明确不做）：模板库一键部署（Nginx/PHP、PostgreSQL 模板已在模板清单，
v2 首个迭代）、Windows 文件管理、历史曲线、远程桌面。

## 7. 目录结构（定稿）

```
lunadash/
├─ app/
│  ├─ main.py            # FastAPI 入口、路由挂载、静态文件
│  ├─ config.py          # 路径、监听、密钥
│  ├─ db.py              # SQLAlchemy engine/session
│  ├─ models.py          # ORM
│  ├─ schemas.py         # Pydantic
│  ├─ security.py        # 密码哈希、JWT、Fernet 库、主密码解锁
│  ├─ deps.py            # 依赖注入（当前用户、权限、解锁校验）
│  ├─ api/               # auth/users/servers/metrics/alerts/audit/terminal/files/docker/winrm
│  ├─ core/              # 采集协议、环形缓冲、告警引擎、审计
│  ├─ connectors/        # ssh.py / sftp.py / winrm.py / docker.py / mock.py
│  └─ vault.py
├─ agents/lunadash-agent.py   # 单文件真实 agent
├─ static/               # bootstrap/echarts/xterm 本地副本 + css + js(ES modules)
│  ├─ js/ app.js dashboard.js server.js terminal.js files.js ...
├─ templates/            # index.html 及各页壳
├─ scripts/              # start.bat / start.sh / systemd / nssm 模板
├─ docs/v1-design.md
└─ README.md
```

## 8. 验收标准（v1 完成定义）

1. 首次启动 → 建 admin + 主密码 → 解锁 → 能登录
2. 内置 2~3 台 mock 节点，大盘曲线动态刷新，无真实网络依赖可全流程演示
3. 阈值告警能触发/恢复，站内通知 + Webhook（本地 echo server 可验）
4. 加一台真实 Linux：SSH 密钥凭据入加密库 → 测试连接 → 终端可交互 → 文件可浏览编辑
5. operator 看不到未授权服务器；admin 增删用户/授权即时生效
6. 高危操作可在审计页查到
7. 双平台启动脚本可用（Windows 实测 .bat，Linux 给 .sh + systemd 模板）

## 9. 实现状态（滚动更新）

### M0 — 可运行骨架 ✅
首次初始化 / 主密码加密凭据库 / JWT 登录 / 两级角色 / 服务器 CRUD 与授权 /
mock 节点实时大盘（ECharts）/ 双平台启动脚本。

### M1 — AWS 风格实例浏览 + SSH 终端 ✅（2026-11）
- 实例浏览页（仿 AWS EC2 控制台）：实例表格（名称/实例ID/状态/类型/可用区/公有IP/状态检查）、
  搜索过滤、勾选与批量按钮、实例状态与操作下拉、启动新实例/编辑模态、底部三张告警/健康卡。
- 实例模型扩展：`instance_id`（自动 `i-` + 16 hex）、`instance_type`、`zone`、`public_ip`、
  `ssh_username`、`auth_type`、`password_enc`、`private_key_enc`；旧 sqlite 自动 ALTER 补列并回填
  `instance_id`（`app/db.py::_migrate_sqlite`）。
- WebSocket SSH 终端：`/ws/servers/{id}/terminal`，cookie 鉴权 + 整机授权；
  asyncssh 真实 SSH（密码/私钥，`known_hosts=None` 内网信任模型）与内置 mock shell；
  客户端 JSON 帧 data/resize，服务端文本输出 + ready/error/exit 控制帧；
  关闭码 4401/4403/4404/4423/1011 与 UI 提示一一对应。
- 验证：`scripts/e2e_m1.py`（24/24：实例字段、凭据加密保存/锁定拒绝、WS mock 终端
  ready/回显/echo/exit）与 `scripts/test_terminal.py`（13/13）均在合入后的隔离实例通过。
- 未实测：真实 SSH 成功路径与私钥认证（本地无可登录目标机），错误路径已覆盖。
- 选择器控件：`static/js/components/picker.js`（无依赖、Bootstrap 风格），支持单选/多选、
  关键字搜索、芯片式已选展示、全选/清空、键盘操作、fixed 定位（模态框内不被裁剪）；
  已用于「实例 → 授权操作员」与「用户 → 授权实例」两处。
- 用户删除：`DELETE /api/users/{id}`，管理员专用；禁止删除自己、禁止删除最后一个启用
  管理员；删除时 SQLAlchemy 自动清理 server_users 授权关联；前端行内删除按钮 + 确认框。
- 验证补充：`scripts/e2e_users.py`（11/11：删除操作员、删除后无法登录、自删 400、
  删除第二管理员、未知用户 404）；选择器经 jsdom 行为测试（多选/搜索/芯片/全选清空/
  单选/ESC 关闭）全绿。
- 去 AWS 强绑定：界面版式参考 EC2 控制台，但「规格（原实例类型）」与「可用区」
  为厂商中立的自由文本，建议值改为 vCPU/内存资源规格与通用可用区/机房名
  （1 vCPU / 1 GB … 16 vCPU / 32 GB；默认/可用区 A/B/机房 1/2/本地）。后端默认值、
  schema 默认与种子数据同步中立化，旧数据不重写（UI 可直接编辑）。

### M2 — 待做
Linux 文件管理（SFTP）、Docker 容器生命周期/日志、真实 agent（`agents/lunadash-agent.py`）。

### v2 — LunaConn 内置远程会话 ✅（2026-11）
- 删除 `app/connectors/ssh.py`、`app/api/terminal.py`、xterm 前端与 `asyncssh` 依赖；
  API/模型/UI 移除 `connector` 字段；旧库中的该列只用于一次性迁移，旧数据端口校正为 3389。
- 新增 `app/connectors/lunaconn.py`：aardwolf 真实 RDP 会话、PIL 帧缓冲、脏矩形
  JPEG/PNG 增量、NLA/TLS/标准 RDP、鼠标/键盘/滚轮/Ctrl+Alt+Del/Unicode 文本输入。
- 新增 `app/api/lunaconn.py`：`/ws/servers/{id}/lunaconn`，二进制帧协议、会话并发限制、
  4401/4403/4404/4422/4423/4429/1011 关闭码与 vault 门禁。
- 新增前端 `static/js/views/lunaconn.js`：canvas 桌面、全屏/重连/画质/文本输入/状态栏。
- `kind=mock` 保留为内置 LunaConn 演示桌面；详情与测试见 [lunaconn.md](lunaconn.md)。
