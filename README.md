# lunadash

跨平台多服务器管理面板（Python + FastAPI + 原生三件套 + Bootstrap 5）。

> 状态：**M1 已落地**（见 [docs/v1-design.md](docs/v1-design.md)）。
> 已完成：首次初始化 / 主密码加密凭据库 / JWT 登录 / 两级角色 / 服务器 CRUD 与授权 /
> mock 节点实时大盘（ECharts）/ 双平台启动脚本 /
> **AWS EC2 风格实例浏览页**（表格/搜索/实例状态/底部告警卡；仅版式参考，
> 规格与可用区为厂商中立的自由文本 + 通用建议值）/ **WebSocket SSH 终端**
> （xterm.js + asyncssh，含 mock 终端外壳）/ 实例字段与旧库自动迁移 /
> 可搜索的单选/多选选择器控件（实例授权、操作员授权）/ 用户删除（含自删与
> 最后管理员保护）。
> 待后续里程碑：文件管理、容器管理、告警、审计、真实 agent、WinRM。

## 快速开始

```bash
# Windows
scripts\start.bat

# Linux / macOS
bash scripts/start.sh
```

首次启动会：自动创建 `.venv` 并安装依赖 → 下载前端静态资源到
`static/vendor/`（Bootstrap / ECharts / xterm）→ 启动面板。

打开 <http://127.0.0.1:8818>：

1. **首次初始化**：创建管理员账号并设置主密码（用于加密远程机器凭据）。
2. **登录** 进入总览：内置 3 台模拟节点（web-01 / db-01 / win-01），
   CPU/内存/磁盘/网络曲线实时刷新，无需任何真实服务器即可体验全部流程。
3. **实例页**（仅管理员，仿 AWS EC2 控制台）：搜索/勾选/实例状态/操作下拉，
   行内可直接打开终端；**连接**：选一台实例 → 点「连接」或行内终端图标。
   - `connector=mock` 的节点免登录即可进入 mock shell（ls/echo/ps 等演示命令）。
   - 真实 SSH 节点需先在「启动新实例」里填入用户名+密码/私钥（保存前需解锁
     凭据库）；打开终端时面板会实时建立 SSH 会话。
4. 左下角「用户」页（仅管理员）管理操作员及其可访问实例。
## 运行要求

- Python 3.11+（推荐 3.12）
- 无打包器、无编译步骤；前端为原生 ES Modules

## 目录结构

```
app/              FastAPI 后端（models/schemas/security/api/core）
agents/           （M2）真实采集 agent 单文件脚本
static/           前端：Bootstrap/ECharts/xterm 本地副本 + ES Modules
scripts/          start.bat / start.sh / download_vendor.py
docs/v1-design.md 需求与架构定稿（/grill-me 产出）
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

## 里程碑路线

- [x] M0：初始化/解锁/登录、两级权限、mock 大盘
- [x] M1：AWS 风格实例浏览、SSH 终端（xterm.js + asyncssh + mock shell）、真实服务器接入
- [ ] M2：Linux 文件管理（SFTP）、Docker 容器生命周期/日志、真实 agent（`agents/lunadash-agent.py`）
- [ ] M3：WinRM 监控/服务/进程、告警引擎、审计日志
- [ ] M4：Compose 模板库一键部署、面板 Docker 镜像、systemd/nssm 模板
## 技术决策摘要

- 采集：目标机 **agent 采指标 + SSH/WinRM 发指令**（100+ 台设计目标），
  M0 内置 mock agent 同机模拟。
- 凭据：主密码 → scrypt → Fernet 加密落盘，密钥仅存内存。
- 授权：整机授权；admin 全权，operator 仅可操作被授权服务器。
- 远程桌面：已明确砍掉（grill 结论），v1 不做。
- SSH 主机密钥：连接使用 `known_hosts=None`（内网信任模型，接受首次探测到的
  主机密钥），存在中间人风险；对公网机器请配合 VPC/跳板/反向代理 TLS 使用，
  后续里程碑再引入 known_hosts 校验。
