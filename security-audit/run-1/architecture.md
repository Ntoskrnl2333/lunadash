# lunadash — architecture summary

## 1. Product, principals, normal authority

LunaDash is a self-hosted server-management panel: a FastAPI app that stores server
inventory, per-server grants, RDP/SSH credentials and operators' accounts, and drives a
browser remote desktop (RDP via aardwolf), an SSH terminal and a file browser against
managed machines. Managed machines run `agents/lunaconn_agent.py`.

Principals and normal authority:

- **Anonymous** — first-run setup, login, vault unlock/lock, `/api/health`, `/api/setup/status`, `/`, `/static/*`, `/docs`.
- **Operator** (`role=operator`) — dashboard, metrics, file read/download, RDP and SSH sessions, only for servers granted via `server_users`.
- **Admin** (`role=admin`) — everything, plus user CRUD, server CRUD/grants, LunaConn peer CRUD/PSK, file writes, connection tests.
- **LunaConn peer** (a managed machine holding a per-peer PSK) — the agent side of the LCHP protocol; grants `control`, `status`, `ssh`, `rdp`, `file` services by configuration.
- **Vault master password holder** — the only principal who can decrypt stored RDP/SSH credentials and peer PSKs.

Protected resources: RDP/SSH credentials (`servers.password_enc`, `luna_peers.psk_enc`), the vault key, admin/operator accounts, per-server authorization, and the managed machines reachable through the panel.

## 2. Comparable baseline

Comparable software — Guacamole, Teleport, Apache Guacamole's guacd, and generic bastion panels — treats the *agent/bastion link* as a trust boundary: the managed node exposes only the specific services it was configured for, and the panel is assumed trusted for credential delivery but not for arbitrary local reach on the node. LunaDash's LCHP design follows that shape (per-peer PSK, explicit service ACL) but the ACL is enforced less strictly than the comparable (see finding `lchp/proxy-metadata-port-pivot` and `lchp/service-acl-stale-after-edit`). Guacamole likewise terminates TLS at the panel; LunaDash leaves TLS to a reverse proxy by documentation.

## 3. Tech stack, deployment paths, offline build/test limits

- Python 3.11+, FastAPI, SQLAlchemy 2 (SQLite), pydantic 2, bcrypt, `cryptography` (Fernet, AES-GCM, HKDF), aardwolf + asyncio, asyncssh, PyYAML.
- Frontend: native ES modules + Bootstrap 5 + xterm.js, served from `static/`; no build step.
- Deployment: `install.py server` (venv, `.env`, systemd unit or Windows scheduled task) or `scripts/start.*`. Panel listens on `LUNADASH_HOST` (default `127.0.0.1:8818`). The LCHP hybrid port listens on `LUNADASH_LCHP_HOST` (default `0.0.0.0:17890`, TCP+UDP) and is the only channel between panel and agent.
- Offline verification is limited: no OS-enforced sandbox is available on this host, so this run executed **no** target code. Tests exist (`scripts/test_lchp.py`, `scripts/test_lunaconn.py`, `scripts/e2e_*.py`) and would be the right vehicle inside a proper sandbox.

## 4. Entry surfaces and important source→sink paths

- HTTP JSON API under `/api/*` (route list in `app/main.py:41-50`), cookie `ld_token` (HS256 JWT) or `Authorization: Bearer`.
- WebSockets: `/ws/servers/{id}/lunaconn` and `/ws/servers/{id}/ssh`; authorized from the cookie in `_authorize` (`app/api/lunaconn.py:69`).
- LCHP over TCP and UDP on one port: cleartext HELLO → HMAC AUTH → READY, then AES-256-GCM frames (`app/lchp/session.py:168-260`).
- LCHP multiplexed streams: `control`, `status`, `ssh`, `rdp`, `file` (`app/lchp/services.py`). The file service is a length-prefixed JSON RPC with `_resolve()` root confinement.
- Browser rendering: server names, hosts, agent-supplied `sysinfo` and remote file names rendered through `el()`/`textContent`/`escapeHtml` (`static/js/common.js`).
- Installer writes `.env` (0600), `lunaconn.yaml` (0600) and generated service assets.

## 5. Trust boundaries and the strongest source-visible control on each

| Boundary | Strongest control |
|---|---|
| Anonymous → panel API | Per-route `Depends(get_current_user)` / `require_admin`; **not** applied to `/api/setup/init`, `/api/vault/unlock`, `/api/vault/lock` |
| Operator → admin actions | `require_admin` on every mutating admin route; role read from DB per request |
| Operator → other users' servers | `get_server_or_403` / `can_access_server` (`app/deps.py:51-71`) on every server-scoped route |
| Browser → panel | `ld_token` cookie, HttpOnly + SameSite=Lax; CSRF mitigated by SameSite + JSON-only bodies + preflight |
| Network → LCHP port | Per-peer PSK HMAC-SHA256 mutual auth + AES-GCM frames; pre-auth allocation is **not** bounded |
| Peer → agent local services | `peer.services` allowlist + per-service handler; **port** inside a service is peer-controlled |
| File RPC → agent filesystem | `FileService._resolve` → `Path.resolve()` + `relative_to(root)` |
| Local user → vault/db | Filesystem permissions only (no explicit mode) |
| Operator → installer output | `write_text(mode=0o600)` for `.env`/agent YAML; 0644 for service assets |

## 6. Repository-relative starting points

`app/api/setup.py`, `app/api/auth.py`, `app/deps.py`, `app/security.py`, `app/lchp/session.py`,
`app/lchp/udp.py`, `app/lchp/services.py`, `app/lchp/supervisor.py`, `app/lchp/runtime.py`,
`agents/lunaconn_agent.py`, `static/js/views/*.js`, `installer/server.py`.

## 7. Prior coverage and exclusions

No prior run exists for this repo. Nothing carried forward. No prior gaps to revalidate.

## 8. Companion selection

- `WEB-PROTOCOL-AND-AUTH.md` — cookie/JWT auth, login, vault endpoints, CSRF, session lifecycle.
- `PROTOCOLS-RPC-AND-MESSAGING.md` — LCHP framing, handshake, stream authorization, file RPC.
- `RESOURCE-EXHAUSTION-AND-AVAILABILITY.md` — pre-auth link/task allocation, stream limits, scrypt amplification.
- `CLIENT-SIDE.md` — DOM sinks for agent/remote-supplied strings.
- `CLOUD-AND-DEPLOYMENT.md` — installer secrets, generated units, `.env` handling.
- Excluded: `MEMORY-SAFETY-AND-BINARY.md` (no native code), `AI-AND-LLM.md` (no model surface), `SUPPLY-CHAIN-AND-RELEASE.md` (no package publishing; vendor assets reviewed under the installer unit), `DATA-ISOLATION-AND-LIFECYCLE.md` (single-tenant panel; per-server grants reviewed under Access control).
