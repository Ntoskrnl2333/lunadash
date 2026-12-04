# Confirmed findings — detail

Full machine-readable records (trace, evidence, conditions, severity, remediation) are in
`findings.json`. This document is the human-readable companion.

---

## 1. `lchp/udp-preauth-link-amplification` — high

**Unauthenticated UDP datagram allocates a link, two asyncio tasks and an 8-second HELLO retransmission burst.**

### Path
| Step | Location | What happens |
|---|---|---|
| Entry | `app/lchp/udp.py:291` `datagram_received` | Any CRC-valid datagram from any source is accepted. |
| Propagate | `app/lchp/udp.py:305` | Unknown `conn_id` → new `UdpLink` in an unbounded `_links` dict. |
| Propagate | `app/lchp/udp.py:77` `UdpLink.__init__` | Starts a 20 ms retransmission ticker task immediately. |
| Propagate | `app/lchp/supervisor.py:168` `_accept` | Hands the link to `handshake(timeout=8.0)`; no concurrency cap. |
| Propagate | `app/lchp/session.py:186` | Sends a cleartext HELLO to the claimed source before any PSK check. |
| Sink | `app/lchp/udp.py:256` `_tick_loop` | Retransmits expired packets with no retry cap. |

### Why it matters
- Default bind `0.0.0.0:17890`, LCHP enabled by default (`app/config.py:49-51`).
- 44-byte input yields a link, a task and repeated ~250-byte HELLOs for up to 8 s (~34–45×
  byte amplification) aimed wherever the source address points.
- Sustained traffic starves the same event loop that serves the panel and RDP/SSH WebSockets.
- Recovery requires restarting the process; there is no admin control that clears the backlog.

### Smallest effective fix
1. In `datagram_received`, only allocate a link when `packet.frame_type == HELLO` (pre-auth frames
   before HELLO are meaningless).
2. Add a global `asyncio.Semaphore(MAX_PENDING_HANDSHAKES)` in `_accept` and a per-source token
   bucket in `UdpEndpoint`.
3. Build the ticker lazily on first send.
4. Cap HELLO retries (e.g. 5) instead of retrying until timeout.

### Bounded reproduction (sandbox only)
Send one 44-byte datagram (MAGIC `0x4C43`, version 1, flags `F_DATA|F_SYN`, random `conn_id`,
valid CRC32C) to an isolated instance and observe HELLO frames returning for ~8 s; repeat with new
`conn_id`s and watch task/link counts grow. Do not run this against a shared or production port.

---

## 2. `web/vault-lock-unauth` — medium

**Anonymous `POST /api/vault/lock` kills every session and locks the vault.**

`app/api/setup.py:85` declares `async def vault_lock()` with no dependency. It awaits
`runtime.disconnect_all()` (`app/lchp/runtime.py:179`), which blanks every in-memory PSK, disables
peers and closes every connection, then calls `vault.lock()` (`app/security.py:152`), discarding the
only decryption key. Vault-gated routes then return 423 until a human unlocks, and the installer
does not persist the master password by default.

Reachability is the limiting factor: the panel binds `127.0.0.1` by default
(`app/config.py:36`), so a network attacker needs a non-loopback bind, a reverse proxy, or local
access. The SPA never calls this route; only `scripts/e2e_smoke.py` and `scripts/test_lunaconn.py`
do.

**Fix**: `user: User = Depends(require_admin)` on the route (and on `/api/vault/unlock`).

---

## 3. `lchp/proxy-metadata-port-pivot` — medium

**A granted service name becomes a grant to any loopback port.**

`_handle_open` (`app/lchp/session.py:419-441`) validates only `service in peer.services` and forwards
the peer's `metadata` unchanged. `proxy_service` (`app/lchp/services.py:226-231`) then does
`target_port = int(metadata.get("port") or port)` and connects to it. The operator-configured
`ssh_port`/`rdp_port` from `build_default_services` is therefore advisory.

Effect: a peer holding only `rdp` can reach Redis, Elasticsearch, an admin port, another local panel
— and can enumerate loopback listeners from connect/error behaviour. The host stays
`ssh_host`/`rdp_host` (loopback by default); only the port is attacker-chosen.

**Fix**: ignore `metadata["port"]`, or accept it only if it equals the configured port / is in an
explicit allowlist.

---

## 4. `lchp/stream-limit-unenforced` — medium

**The advertised 256-stream limit is never enforced.**

READY advertises `"stream_limit": 256` (`app/lchp/session.py:231`); nothing stores or compares it.
Every OPEN that names an allowed service inserts a `Stream` and spawns a handler task
(`session.py:419-441`), and the ssh/rdp handlers open a real TCP connection each
(`services.py:231`). A peer can also advertise `window: 0`, parking each handler in
`Stream.write` while it holds the socket.

**Fix**: keep `self._stream_limit` from READY, reject OPEN past it, and clamp the peer window.

---

## 5. `lchp/no-forward-secrecy` — medium

**The long-term PSK alone determines every session key.**

`derive_keys(psk, transcript)` (`app/lchp/crypto.py:65`) is HKDF-SHA256 with the public transcript as
salt and the PSK as IKM. There is no ephemeral Diffie-Hellman and no rekey (`session.py:248`). HELLO
and AUTH are cleartext, so everything needed to recompute the keys is on the wire except the PSK.

A passive recorder who later obtains the PSK — via the vault, a backup, memory, or the weak-PSK path
— decrypts every recorded RDP frame, SSH byte stream, file RPC and status feed.

**Fix**: add X25519 ephemeral exchange authenticated by the PSK proof and mix the shared secret into
HKDF; until then, document the property and rotate PSKs on a schedule.

---

## 6. `web/jwt-no-revocation` — medium

**Password reset and logout leave existing tokens valid.**

Claims are `sub/role/iat/exp` only (`app/security.py:64`); `get_current_user` checks signature and
expiry (`deps.py:19`), never a revocation state. `update_user` rewrites `password_hash`
(`app/api/users.py:90`) without touching tokens; logout only deletes the cookie (`app/api/auth.py:38`).

A stolen token survives the standard recovery action for up to the 12 h TTL. Disabling the account is
the only effective revocation today.

**Fix**: add `token_version` to `User`, put it in the claims, compare on every request, and bump it
on password change, logout, and disable.

---

## 7. `lchp/service-acl-stale-after-edit` — low

**ACL edits do not reach live connections.**

`reload_peers` builds new `PeerConfig` objects and `upsert_peer` replaces the registry entry
(`supervisor.py:126`), but a `PeerConnection` keeps the object captured at handshake
(`session.py:140`) and `_handle_open` authorizes against it (`session.py:430`). Connections are
closed only when the peer is disabled (`runtime.py:236`).

Removing `file` or `ssh` from a connected peer has no immediate effect. Impact is bounded because the
peer still holds a valid PSK and could reconnect; the defect is that displayed policy and enforced
policy disagree.

**Fix**: on reload, close (or re-point) connections whose `services` differ.

---

## 8. `web/dom-xss-modal-title` — low

**Stored names reach `innerHTML` through `openModal()`.**

`openModal` interpolates `title` into `modalEl.innerHTML` (`static/js/ui.js:12`). Two call sites pass
stored admin-controlled text unescaped: `instances.js:497` (`测试连接 · ${s.name}`) and
`users.js:137` (`编辑用户 · ${u.username}`). The sibling dialogs escape the same fields
(`instances.js:648`, `users.js:70`), so the omission is accidental.

Only an admin can create servers or users (`app/api/servers.py:76-90`, `app/api/users.py:54`), so the
payload must be planted by an admin (or a shared admin login) — hence *low*. It becomes critical if
any operator-, agent- or import-supplied value ever reaches these fields. There is no CSP
(`static/index.html` sets none; `app/main.py` adds no headers), so nothing constrains execution.

**Fix**: set the title with `textContent` inside `openModal`, and add a CSP.

---

## 9. `web/unauth-state-disclosure` — informational

`/api/setup/status` (`app/api/setup.py:18`) and `/api/health` (`app/main.py:51`) are public and return
`admin_created`, `vault_initialized`, `vault_unlocked`, `vault_locked`. Useful for timing the
first-run window and the unlocked window; no data disclosure.

---

## 10. `web/openapi-docs-unauth` — informational

FastAPI defaults publish `/docs`, `/redoc` and `/openapi.json` (`app/main.py:39`), enumerating every
admin route and request model. Disable them or gate them.

---

## Disproved hypotheses (kept to prevent re-reporting)

| Fingerprint | Why it is not a finding |
|---|---|
| `web/files-path-traversal` | `FileService._resolve` resolves then requires `relative_to(root)`; `..`, absolute, drive-letter, UNC and symlink escapes are rejected (`app/lchp/services.py:267-286`). |
| `web/csrf-json-mutations` | SameSite=Lax cookie + JSON-only bodies (preflight never granted, no `CORSMiddleware`) + no state-changing GETs. |
| `web/operator-privilege-escalation` | `require_admin` reads the DB role; grants enforced per server on every scoped route. |
| `web/jwt-alg-confusion` | The header is never parsed; HMAC-SHA256 with the server secret is always recomputed. |
| `web/ws-cross-site-hijack` | SameSite=Lax keeps the cookie off a cross-site WebSocket upgrade; no cookie ⇒ 4401. |
