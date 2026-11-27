# lunadash

跨平台多服务器管理面板（Python + FastAPI + 原生 ES Modules + Bootstrap 5）。

> 状态：**v2 / LunaConn 已落地**。面板只提供内置 **LunaConn** 远程会话，不再有连接器选择。
> SSH / WinRM / Docker 连接器与 xterm 终端已全部移除。
> 设计契约见 [docs/lunaconn.md](docs/lunaconn.md)。

## 功能

- 首次初始化：管理员账号 + 主密码（scrypt → Fernet），远程凭据加密落盘。
- JWT 登录、admin/operator 两级角色、按实例授权、用户删除保护。
- 实例浏览（AWS EC2 风格版式）：搜索、勾选、状态、规格/可用区/公有 IP。
- **LunaConn 远程桌面**：服务端使用 aardwolf 建立真实 RDP 会话，把桌面帧通过
  WebSocket 推送到浏览器 canvas；鼠标、键盘、滚轮、Ctrl+Alt+Del、文本输入
  回传；支持全屏、重连、画质调节、实时帧率/码率显示。
- 内置 3 台 `kind=mock` 演示实例：无需任何真实服务器即可体验完整 LunaConn
  帧流/输入链路（演示桌面不是第二种远程协议，仍由 LunaConn 会话协议驱动）。
- 实时指标大盘（ECharts，mock agent 模拟数据）。
- 可搜索单选/多选选择器；双平台启动脚本；旧 SQLite 自动迁移。

![LunaConn 真实 Windows 10 桌面](docs/assets/lunaconn-real-win10.png)

*真实 Windows 10 Pro VM 通过 LunaConn 在浏览器中显示；服务端 NLA 认证，1280×800。*

## 快速开始

```bash
# Windows
scripts\start.bat

# Linux / macOS
bash scripts/start.sh
```

首次启动会：自动创建 `.venv` 并安装依赖 → 下载前端静态资源到
`static/vendor/`（Bootstrap / ECharts）→ 启动面板。

打开 <http://127.0.0.1:8818>：

1. **首次初始化**：创建管理员账号并设置主密码（用于加密 RDP 密码）。
2. **登录** 进入总览：内置 3 台 LunaConn 演示实例，CPU/内存/磁盘/网络曲线实时刷新。
3. **实例页**：搜索/勾选/编辑；**远程桌面**：选一台实例 → 点「远程桌面」或
   行内显示器图标。
   - 演示实例：直接打开内置演示桌面，可移动鼠标、点击“点击测试按钮”、输入文本。
   - 真实实例：在「启动新实例」中填写主机/IP、端口（默认 3389）、RDP 用户名、
     域（可选）、密码、分辨率；保存密码前需解锁凭据库。打开远程桌面时面板会
     实时建立 RDP 会话（NLA/TLS/标准 RDP 由服务端自动协商）。
4. 「用户」页（仅管理员）管理操作员及其可访问实例。

## 运行要求

- Python 3.11+（推荐 3.12）
- 目标机开放 RDP（Windows 默认 3389；Linux 可用 xrdp）
- 无打包器、无编译步骤；前端为原生 ES Modules
- 依赖：`aardwolf`（服务端 RDP 客户端）+ `pillow`（帧编码）

## 目录结构

```
app/              FastAPI 后端（connectors / api / models / security / core）
app/connectors/   types.py（共享类型）+ lunaconn.py + lunaconn_demo.py
static/           前端：Bootstrap/ECharts 本地副本 + ES Modules + lunaconn.js
scripts/          start.bat / start.sh / download_vendor.py / test_lunaconn.py
docs/lunaconn.md    LunaConn 与 WebSocket 协议契约
docs/v1-design.md v1 需求与架构历史（v2 已用 LunaConn 取代 SSH 终端）
data/             运行时状态（SQLite + 加密凭据库），不入库
```

## 配置（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `LUNADASH_HOST` | `127.0.0.1` | 监听地址 |
| `LUNADASH_PORT` | `8818` | 监听端口 |
| `LUNADASH_HOME` | `<repo>/data` | 数据目录（db + vault） |
| `LUNADASH_JWT_SECRET` | 开发默认值 | 生产环境务必覆盖 |
| `LUNADASH_MASTER_PASSWORD` | 空 | 设置后启动时自动解锁凭据库 |
| `LUNADASH_METRIC_INTERVAL` | `2` | 指标采样间隔（秒） |
| `LUNADASH_RING_SECONDS` | `1800` | 实时环形缓冲时长（秒） |

## LunaConn 安全模型

- RDP 密码只在主密码解锁凭据库后解密；API 永不回显密码。
- RDP 服务端证书通常是内网自签名证书，默认 `rdp_ignore_cert=true` 接受；
  关闭后走正常证书校验。
- 每个实例同一时刻只允许一个 LunaConn 会话（Windows 单会话限制），面板全局
  最多 8 个会话；会话结束/浏览器关闭会立即释放上游 RDP 连接。
- 面板自身建议只监听内网或放在反向代理 TLS 之后。

## 测试

```bash
# 隔离实例（演示 LunaConn 全链路）
$env:LUNADASH_HOME = "work/data-lunaconn-test"
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8899
.venv\Scripts\python.exe scripts\test_lunaconn.py --port 8899

# 真实 RDP 目标冒烟（可选）
.venv\Scripts\python.exe scripts\e2e_lunaconn_real.py --host 192.168.2.x --user admin --password '***'
```

`scripts/test_lunaconn.py` 覆盖：connector 字段已移除的数据契约、密码加密/锁定
拒绝、演示 WebSocket ready + 二进制帧解码、鼠标/键盘/文本输入、
ping/pong、未认证 4401、凭据库锁定 4423、并发会话 4429。

## 里程碑路线

- [x] M0：初始化/解锁/登录、两级权限、mock 大盘
- [x] M1：AWS 风格实例浏览、SSH 终端（已移除）
- [x] v2：**LunaConn 内置远程会话**（真实 RDP + 演示桌面，无连接器注册表/选择）
- [x] v2：前端 LunaConn canvas 查看器、全屏/重连/画质/Ctrl+Alt+Del/文本输入
- [ ] M2：Linux 文件管理、容器生命周期/日志、真实采集 agent
- [ ] M3：告警引擎、审计日志
- [ ] M4：Compose 模板库、面板 Docker 镜像、systemd/nssm 模板

## 技术决策摘要

- 远程会话：LunaConn 是唯一内置实现，没有 `connector` 字段、注册表或选择入口。
- 采集：目标机 agent 采指标（规划中），M0 内置 mock agent 同机模拟。
- 凭据：主密码 → scrypt → Fernet 加密落盘，密钥仅存内存。
- 授权：整机授权；admin 全权，operator 仅可操作被授权服务器。
- RDP 帧传输：服务端维护 PIL 帧缓冲与脏矩形，按 fps 合并后发 JPEG/PNG 增量；
  浏览器只做 canvas 绘制和输入采集。
