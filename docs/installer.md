# LunaDash 命令行交互式安装器

状态：**已实现**。入口为仓库根目录的 `install.py`，同时覆盖服务端（面板）与子机（LunaConn agent）两种角色。

安装器只依赖 Python 标准库，可以在 `.venv` 创建之前运行；所有依赖安装、配置生成、自启动与服务注册都由它完成。

```text
python install.py                  # 交互式菜单
python install.py server           # 安装/更新面板
python install.py client           # 安装/更新子机
```

---

## 1. 设计目标

| 目标 | 实现方式 |
|---|---|
| 零外部依赖 | 安装器只使用标准库；`.env` 解析放在 `app/envfile.py`，不需要 PyYAML |
| 双端一个入口 | `server` / `client` 子命令；无参数时进入菜单 |
| 可重复执行 | 再次运行进入更新模式，保留 JWT 密钥、节点 ID、PSK 等身份信息 |
| 安全默认 | 秘密文件权限 `0600`；日志中脱敏；首次安装不预写主密码；面板默认 `127.0.0.1` |
| 可预演 | `--dry-run` 完整走一遍提问与校验，但不写任何文件 |
| 可自动化 | `-y/--yes` 加命令行参数，无 TTY 也能执行 |
| 跨平台 | Windows 生成 `.bat`/`.vbs`/计划任务/NSSM 脚本；Linux 生成 `systemd` 单元；macOS 生成启动脚本 |

安装器不会复制项目文件：它把当前所在的 LunaDash 项目目录作为安装目录（可用 `--repo` 指定），在项目内创建 `.venv`、`.env`、`deploy/` 等。

---

## 2. 代码结构

```text
install.py                 入口（UTF-8 输出处理、参数分发）
install.bat                Windows 双击/命令行包装
install.sh                 Linux/macOS 包装
installer/
  cli.py                   argparse、菜单、退出码
  ui.py                    彩色输出、提问、校验、日志
  core.py                  虚拟环境、pip、端口、文件、参数校验
  server.py                服务端 5 步安装流程 + 启动自检
  client.py                子机 5 步安装流程 + agent 自检
  service_assets.py        systemd / Windows 脚本模板与注册
  errors.py                InstallError / UserAbort
app/envfile.py             .env 解析/写入（面板与安装器共用）
requirements-agent.txt     子机最小依赖（cryptography / PyYAML / psutil）
```

生成物（默认都在项目目录下，且已被 `.gitignore` 忽略）：

```text
.env                       服务端运行配置（JWT、监听地址、数据目录、可选主密码）
lunaconn.yaml              子机 agent 配置（含 PSK）
lunaconn.installer.json    子机安装状态（用于更新时恢复 node_id/PSK）
deploy/                    启动脚本、systemd 单元、Windows 任务/NSSM 脚本
deploy/backups/            安装器覆盖配置前的备份
data/                      服务端默认数据目录；子机日志在 data/logs/
install.log                安装日志（可用 --log-file 覆盖）
```

---

## 3. 快速开始

### 3.1 服务端（控制机）

```bash
# Windows
python install.py server
# 或双击 install.bat

# Linux / macOS
python install.py server
```

交互流程：

1. 数据目录；
2. 面板监听地址/端口、LCHP 监听地址/端口；
3. JWT 密钥（自动生成或保留）、可选自动解锁主密码；
4. 虚拟环境、依赖安装、PyPI 镜像、前端静态资源；
5. 自启动方式、确认、启动自检。

安装完成后：

```text
浏览器打开 http://127.0.0.1:8818
→ 创建管理员账号与主密码
→ LunaConn 页添加子机节点
```

### 3.2 子机（目标服务器）

```bash
python install.py client
```

需要提前从面板 **LunaConn** 页面顶部取得面板节点 ID，并按网络拓扑决定拨号方向。

非交互示例：

```bash
python install.py client --yes \
  --dash-node-id 22222222-2222-4222-8222-222222222222 \
  --dash-endpoint 10.0.0.5:17890 \
  --services control,status,ssh,rdp,file \
  --file-root /srv/share
```

安装完成后，把输出中的 `node_id`、PSK、服务列表与拨号方式填到面板 LunaConn 页。

---

## 4. 服务端安装流程

### 4.1 五个步骤

| 步骤 | 询问内容 | 默认值 |
|---|---|---|
| 1 | 数据目录 | `<repo>/data` 或旧 `.env` 中的 `LUNADASH_HOME` |
| 2 | 面板地址、面板端口、LCHP 地址/端口、重试间隔 | `127.0.0.1:8818`、`0.0.0.0:17890`、10 秒 |
| 3 | JWT 密钥、自动解锁主密码 | 自动生成 48 字节随机值；不启用自动解锁 |
| 4 | 虚拟环境、依赖、PyPI 镜像、前端资源 | `<repo>/.venv`、安装 `requirements.txt`、下载 vendor |
| 5 | 自启动方式、启动自检 | 仅生成文件；自检默认执行 |

### 4.2 首次安装与主密码

首次安装时凭据库尚不存在，安装器**不会**把主密码写进 `.env`。原因：面板启动时会先用环境变量初始化凭据库，如果安装器写入的密码与网页初始化时输入的不一致，之后将无法解锁。

正确顺序：

1. 安装并启动面板；
2. 在网页完成初始化，设置主密码；
3. 如需无人值守自动解锁，再次运行 `python install.py server`，选择自动解锁并输入同一主密码。

自动解锁密码会以明文写入 `.env`（权限 `0600`），请自行评估风险。

### 4.3 JWT 密钥

- 已有 `.env` 中长度足够的 `LUNADASH_JWT_SECRET` 会原样保留；
- 没有或仍是开发默认值时自动生成；
- `--rotate-jwt` 强制更换，所有现有登录会话立即失效。

### 4.4 生成的文件

| 文件 | 作用 |
|---|---|
| `.env` | 运行配置，启动时由 `app/config.py` 自动加载 |
| `deploy/start-panel.bat` / `.sh` | 手动启动脚本 |
| `deploy/lunadash.service` | Linux systemd 单元（系统或用户范围） |
| `deploy/install-service.sh` / `uninstall-service.sh` | 安装/移除 systemd 服务 |
| `deploy/install-task.ps1` / `uninstall-task.ps1` | Windows 登录自启计划任务 |
| `deploy/nssm-install-panel.ps1` / `nssm-uninstall-panel.ps1` | Windows 真·服务（需 NSSM + 管理员） |
| `deploy/run-hidden-panel.vbs` | 计划任务使用的隐藏窗口启动器 |
| `deploy/backups/` | 覆盖 `.env` 前的备份 |

启动脚本与服务单元执行 `python -m app.main`，监听地址/端口来自 `.env`；修改 `.env` 后重启即可生效。

---

## 5. 子机安装流程

### 5.1 五个步骤

| 步骤 | 询问内容 | 默认值 |
|---|---|---|
| 1 | 节点 ID、名称、监听地址、监听端口 | 自动 UUID、主机名、`0.0.0.0:17890` |
| 2 | 拨号方向、面板端点、面板节点 ID、传输顺序、PSK | 子机主动拨号；自动生成 PSK |
| 3 | 启用的服务、本机 SSH/RDP 端口、文件根目录、文件可写 | 全部服务；22/3389；文件根目录为空则自动禁用 file |
| 4 | 虚拟环境、依赖、镜像、自启动 | `<repo>/.venv`、`requirements-agent.txt` |
| 5 | 启动自检、确认 | 自检默认执行 |

### 5.2 拨号方向

| 选择 | 生成的 agent 配置 | 面板 LunaConn 节点应如何配置 |
|---|---|---|
| 子机主动连接面板 | `dial: true` + 面板端点 | 关闭“本机主动拨号”，端点留空（仅入站） |
| 仅等待面板拨入 | `dial: false`，端点可空 | 开启主动拨号，端点填 `<子机可达 IP>:17890` |
| 双向拨号 | `dial: true` + 面板端点 | 开启主动拨号并填写子机端点 |

至少有一方可达即可。双方都可拨号时，重复连接会按握手 `session_id` 去重。

### 5.3 PSK

- 默认自动生成 32 字节 URL-safe 随机值；
- 更新安装时从 `lunaconn.installer.json` 恢复，默认保留；
- 安装完成时在终端显示一次（日志中为 `<已隐藏>`），也可以从 `lunaconn.yaml` 读取；
- 面板节点中的 PSK 必须与 agent 完全一致。

`lunaconn.installer.json` 是安装器的状态文件，包含 PSK，权限同样为 `0600`。它让 `install.py client --force` 在更新时保留 `node_id` 与 PSK，避免面板绑定失效。

### 5.4 文件服务

`services.file_roots` 为空时 agent 不注册 file 服务。安装器在检测到“启用了 file 但没有根目录”时自动移除 file 服务并给出警告。根目录是白名单，越界路径会被 agent 拒绝。

### 5.5 子机依赖

子机只需要：

```text
cryptography>=42
PyYAML>=6.0
psutil>=5.9
```

由 `requirements-agent.txt` 安装，不安装 FastAPI/aardwolf/asyncssh 等面板依赖。

---

## 6. 配置与环境变量

### 6.1 `.env` 的加载规则

`app/config.py` 在创建 `Settings` 之前查找环境变量文件：

1. `LUNADASH_ENV_FILE` 指定的路径；否则
2. `<repo>/.env`。

文件不存在则忽略；格式错误只打印警告，不阻止启动。加载采用 `setdefault` 语义：**真实进程环境变量优先于 `.env`**。

服务端安装器写入的键：

```dotenv
LUNADASH_HOST="127.0.0.1"
LUNADASH_PORT="8818"
LUNADASH_HOME="C:\\Users\\me\\lunadash\\data"
LUNADASH_JWT_SECRET="..."
LUNADASH_LCHP_HOST="0.0.0.0"
LUNADASH_LCHP_PORT="17890"
LUNADASH_LCHP_RETRY="10"
# 可选，且只在凭据库已存在时写入
LUNADASH_MASTER_PASSWORD="..."
```

未知的自定义键会在重新安装时原样保留。

### 6.2 优先级

```text
进程环境变量  >  .env（LUNADASH_ENV_FILE 或 <repo>/.env）  > 代码默认值
```

如果 shell 或 systemd 环境里已经设置了 `LUNADASH_HOST`，安装器写入 `.env` 的值不会生效；安装器启动时会提示这一冲突。

### 6.3 权限

POSIX 下 `.env`、`lunaconn.yaml`、`lunaconn.installer.json`、备份文件均写为 `0600`。Windows 没有等价的 POSIX 位，请用 ACL/磁盘权限保护项目目录。

---

## 7. 开机自启

### 7.1 Linux systemd

安装器生成与所选范围匹配的单元：

- 系统服务：`/etc/systemd/system/lunadash.service`，`WantedBy=multi-user.target`；
- 用户服务：`~/.config/systemd/user/...`，`WantedBy=default.target`，不写 `User=`。

交互式选择“安装为系统服务”需要 root；非 root 时安装器只生成文件，并提示：

```bash
sudo bash deploy/install-service.sh
```

用户服务如果需要在注销后继续运行：

```bash
loginctl enable-linger "$USER"
```
> 建议先用将要运行服务的普通用户执行安装器，再仅用 `sudo bash deploy/install-service.sh` 安装单元；这样 `.env` 与 `data/` 的属主和 systemd 的 `User=` 一致。若直接以 root 运行安装器，服务会以 root 运行。

`--service` 在非交互模式下的行为：root 安装系统服务，非 root 安装用户服务；可用 `--service-scope` 强制。

### 7.2 Windows

- **计划任务（无需管理员）**：`deploy/install-task.ps1`，登录后由 `wscript.exe` 隐藏启动；
- **NSSM 服务（需要管理员）**：`deploy/nssm-install-panel.ps1`，开机启动、失败自动重启、日志写到 `data/logs/`；以管理员身份运行。

安装器只在你选择“注册计划任务”或传入 `--service` 时执行 PowerShell 注册；不会自动安装 NSSM，也不会提权。

### 7.3 macOS

生成 `deploy/start-panel.sh` / `start-agent.sh`；不自动生成 launchd 配置，可自行用 launchd 或第三方工具托管。

---

## 8. 非交互与自动化

### 8.1 通用参数

| 参数 | 说明 |
|---|---|
| `--repo PATH` | 项目目录（默认 `install.py` 所在目录） |
| `-y, --yes` | 非交互，使用参数与默认值 |
| `--dry-run` | 只显示计划，不写文件 |
| `--no-color` | 禁用 ANSI 颜色 |
| `--verbose` | 打印执行的命令与完整输出 |
| `--log-file PATH` | 安装日志路径（默认 `<repo>/install.log`；dry-run 不写日志） |

### 8.2 服务端参数

| 参数 | 说明 |
|---|---|
| `--data-dir PATH` | 数据目录 |
| `--host HOST` / `--port N` | 面板监听 |
| `--lchp-host HOST` / `--lchp-port N` | LCHP 监听 |
| `--lchp-retry SECONDS` | peer 重试间隔 |
| `--venv PATH` | 虚拟环境目录 |
| `--skip-deps` / `--skip-vendor` | 跳过依赖 / 前端资源 |
| `--index-url URL` | PyPI 镜像 |
| `--service` / `--no-service` | 是否立即注册自启动 |
| `--service-scope user\|system` | Linux systemd 范围 |
| `--verify` / `--no-verify` | 启动自检 |
| `--rotate-jwt` | 强制轮换 JWT 密钥 |
| `--reset-env` | 损坏 `.env` 时直接重建 |
| `--auto-unlock` / `--no-auto-unlock` | 主密码自动解锁 |
| `--master-password` | 自动解锁主密码（建议用环境变量，见下） |

命令行传主密码会进入 shell 历史，推荐：

```bash
export LUNADASH_INSTALL_MASTER_PASSWORD='...'
python install.py server --yes --auto-unlock
```

### 8.3 子机参数

| 参数 | 说明 |
|---|---|
| `--config PATH` | agent YAML 路径（默认 `<repo>/lunaconn.yaml`） |
| `--node-id ID` / `--node-name NAME` | 子机身份 |
| `--listen HOST` / `--agent-port N` | LCHP 监听 |
| `--dash-node-id ID` | 面板节点 ID（必填） |
| `--dash-endpoint HOST:PORT` | 面板端点，可重复 |
| `--dial` / `--no-dial` | 子机是否主动拨号 |
| `--transports LIST` | `udp,tcp` 或 `tcp,udp` |
| `--psk STRING` | PSK（默认生成或沿用旧值） |
| `--services LIST` | `control,status,ssh,rdp,file` 的组合 |
| `--ssh-port N` / `--rdp-port N` | 本机端口 |
| `--file-root PATH` | 文件根目录，可重复；全空则禁用 file |
| `--file-readonly` | 禁止文件写操作 |
| `--force` | 覆盖已有配置（自动备份） |
| `--service` / `--no-service` | 是否立即注册自启动 |
| `--verify` / `--no-verify` | agent 自检 |
| `--venv PATH` / `--skip-deps` / `--index-url URL` | 虚拟环境与依赖 |
| `--service-scope user\|system` | Linux systemd 范围 |

### 8.4 退出码

| 退出码 | 含义 |
|---|---|
| `0` | 安装完成（可能有警告，例如前端资源下载失败、服务注册失败） |
| `1` | 参数/配置/依赖等致命错误 |
| `130` | 用户取消或输入中断 |

### 8.5 示例

```bash
# 预演，不落盘
python install.py server --yes --dry-run --host 0.0.0.0

# 面板：指定数据目录、立即安装 systemd 用户服务、不做自检
python install.py server --yes \
  --data-dir /var/lib/lunadash --host 0.0.0.0 --port 8818 \
  --service --service-scope user --no-verify

# 子机：NAT 后主动连面板
python install.py client --yes \
  --config /etc/lunaconn.yaml \
  --dash-node-id <panel-node-id> \
  --dash-endpoint panel.example.com:17890 \
  --services control,status,ssh,rdp,file \
  --file-root /srv/share --service

# 子机：面板主动拨入，只读文件服务
python install.py client --yes --force \
  --config /etc/lunaconn.yaml \
  --dash-node-id <panel-node-id> \
  --no-dial --file-root /srv/share --file-readonly
```

---

## 9. 自检

### 9.1 服务端

1. 在 `<repo>` 下创建临时工作目录与临时 `LUNADASH_HOME`；
2. 关闭 LCHP（`LUNADASH_LCHP_ENABLED=0`），避免与正在运行的面板抢 17890；
3. 用随机空闲端口启动 `uvicorn app.main:app`；
4. 轮询 `/api/health`，成功返回 `{"ok": true}` 即通过；
5. 停止进程并删除临时目录。

自检不会修改真实数据目录，也不会占用面板端口。

### 9.2 子机

1. 用虚拟环境 Python 导入 `app.lchp` 并解析 YAML；
2. 检查 `listen:port` 的 TCP/UDP 是否空闲（已占用时跳过启动，视为可能已有 agent 在运行）；
3. 启动 agent 约 10 秒，扫描日志：
   - `listening on`：监听成功；
   - `connected over`：已与面板握手成功。

未连上面板不算失败，agent 会按 `retry_interval` 自动重试。

自检失败只打印警告，不改变安装结果；自动化场景可用 `--no-verify` 跳过。

---

## 10. 更新、备份与卸载

### 10.1 更新

直接重新运行同一条命令即可。安装器会：

- 从 `.env` / `lunaconn.installer.json` 读取旧值作为默认值；
- 保留 JWT 密钥、子机 `node_id`、PSK、面板节点 ID；
- 用命令行参数覆盖旧值；
- 覆盖前把旧文件复制到 `deploy/backups/`。

更新 `.env` 时建议先停止面板，避免 Windows 文件锁或配置热加载不一致。

子机已有配置但缺少 `lunaconn.installer.json` 时，无法自动恢复 PSK；非交互模式必须加 `--force`，并建议显式传 `--node-id` / `--psk`。

### 10.2 备份

`deploy/backups/` 中是带时间戳的 `.env`、`lunaconn.yaml`、`lunaconn.installer.json` 副本，权限 `0600`。安装器不会自动清理旧备份。

### 10.3 卸载

```bash
# Linux systemd
sudo bash deploy/uninstall-service.sh      # 系统服务
bash deploy/uninstall-service.sh           # 用户服务

# Windows 计划任务
powershell -ExecutionPolicy Bypass -File deploy/uninstall-task.ps1

# Windows NSSM
powershell -ExecutionPolicy Bypass -File deploy\nssm-uninstall-panel.ps1
```

卸载脚本只停止/删除自启动项，**不会删除** `.env`、`lunaconn.yaml`、`data/` 与 `deploy/`。数据目录包含 SQLite 与凭据库，删除前请自行确认并备份。

---

## 11. 安全注意事项

- `.env`、`lunaconn.yaml`、`lunaconn.installer.json` 都包含秘密；不要提交到版本库（仓库 `.gitignore` 已覆盖）。
- 安装日志会脱敏 PSK/主密码，但终端回滚里可能仍出现一次新 PSK；配置完成后请清理终端记录。
- 面板默认只监听回环地址。改成 `0.0.0.0` 时，务必配合防火墙/VPN，生产环境建议放在 HTTPS 反向代理之后。
- `17890` 只应暴露在管理网/VPN；公网直连不符合项目的安全模型。
- 主密码自动解锁会把密码明文写入 `.env`；如果不需要无人值守，建议关闭。
- Windows 上请限制项目目录与 `deploy/backups/` 的 ACL，避免其他用户读取 PSK。
- 文件服务只允许 `file_roots` 白名单内的路径；生产环境建议用 `--file-readonly`。

---

## 12. 故障排查

| 现象 | 处理 |
|---|---|
| `需要 Python 3.11 或更高版本` | 安装 Python 3.11+，用 `python --version` 确认 |
| 虚拟环境创建失败 | 检查 Python 是否带 `venv` 模块；Debian/Ubuntu 安装 `python3-venv` |
| pip 安装慢/失败 | 使用 `--index-url` 指向镜像；HTTP 镜像会自动附加 `--trusted-host` |
| 前端资源下载失败 | 页面样式会缺失；网络恢复后重新运行安装器，或手动执行 `python scripts/download_vendor.py` |
| 端口被占用 | 修改 `--port` / `--lchp-port`；或停止已有面板/agent |
| 面板启动即报 `.env` 错误 | 修复文件，或 `python install.py server --reset-env` 备份后重建 |
| `.env` 值不生效 | 检查 shell/service 中是否有同名环境变量；真实环境变量优先 |
| 子机一直“等待 LunaDash” | 检查拨号方向、面板节点 ID、PSK、端点可达性与防火墙；至少一方必须能访问另一方 |
| 面板显示 peer“仅入站” | 面板节点关闭了主动拨号，等待子机连入；确认子机 `dial: true` 且端点正确 |
| systemd 用户服务启动失败 | 执行 `systemctl --user status ...`；必要时 `loginctl enable-linger $USER` |
| Windows 计划任务没有启动 | 用任务计划程序查看历史；确认 `run-hidden-*.vbs` 与启动脚本路径存在 |
| NSSM 安装失败 | 确认管理员权限、`nssm` 在 PATH、服务名未冲突；先运行卸载脚本 |
| PowerShell 脚本被策略阻止 | 使用 `powershell -ExecutionPolicy Bypass -File ...` |

---

## 13. 测试

```bash
# 安装器：dotenv、配置生成、dry-run、更新、服务模板
.venv\Scripts\python.exe scripts\test_installer.py          # Windows
.venv/bin/python scripts/test_installer.py                  # Linux/macOS
```

测试只会在 `.tmp-installer-tests-*` 临时项目树中操作，不会读写仓库自己的 `.env`、`deploy/` 或 `data/`。
