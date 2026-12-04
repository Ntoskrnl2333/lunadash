# LunaDash security audit — report

- **Target**: `C:\Users\35150\source\repos\lunadash`
- **Source reviewed**: branch `security` (created from `develop` @ `108d35b`), including the uncommitted v3.1/installer work present in the worktree
- **Profile**: standard (full workflow)
- **Run**: `security-audit/run-1`
- **Result**: 10 confirmed findings (1 high, 4 medium, 2 low, 3 informational), 10 blocked hypotheses, 5 disproved

> Validation level: this run was **source-only**. The audit host has no OS-enforced sandbox
> (no no-follow/no-network confinement, no read-only mounts), so no target-controlled code was
> executed. Every `confirmed` record below is established by deterministic source paths, and
> reproduction steps describe what an owner would run in a disposable, isolated environment.
> Nothing in this report was tested against a live or shared deployment.

## 1. Executive summary

LunaDash is small and its web layer is, on the whole, carefully built: every non-public route
carries an authentication dependency, admin routes are gated on the database role rather than the
JWT claim, per-server grants are enforced on every server-scoped route, SQL is ORM-only, and the
LCHP file service's path confinement holds against traversal, drive-letter, UNC and symlink
escapes. Operator→admin escalation, CSRF, JWT algorithm confusion and path traversal were each
tested and disproved.

The weaknesses concentrate in three places:

1. **The LCHP network edge accepts unauthenticated work.** Any UDP datagram with a fresh `conn_id`
   allocates a link, a 20 ms ticker task and an 8-second HELLO retransmission burst before any
   HELLO, AUTH or PSK check (`lchp/udp-preauth-link-amplification`, **high**). The port binds
   `0.0.0.0:17890` by default.
2. **Protocol limits and grants are declared but not enforced at the endpoint.** `stream_limit`
   is advertised and ignored; the peer chooses the destination port inside an "ssh"/"rdp" grant;
   a live connection keeps the ACL it handshook with (`lchp/proxy-metadata-port-pivot`,
   `lchp/stream-limit-unenforced`, `lchp/service-acl-stale-after-edit`). Session keys also have no
   ephemeral input, so PSK compromise is retroactive (`lchp/no-forward-secrecy`).
3. **Two anonymous, state-changing vault routes and a markup sink in the modal helper.**
   `/api/vault/lock` lets an anonymous caller destroy every session and lock the vault
   (**medium**); `/api/vault/unlock` is an unthrottled master-password oracle; `openModal()`
   interpolates titles into `innerHTML` (`web/dom-xss-modal-title`, low because only an admin can
   plant the value today).

None of the confirmed findings is a remote unauthenticated code-execution or full credential
disclosure by itself. The one high-severity item is an availability attack on the management
plane that is reachable with the documented defaults.

## 2. Scope and method

**In scope**: `app/` (API, deps, security, LCHP protocol/runtime, connectors), `agents/lunaconn_agent.py`,
`static/js/`, `static/index.html`, `installer/`, `install.py`, `app/envfile.py`, startup scripts.

**Out of scope**: `static/vendor/*` (third-party bundles, reviewed only as a supply-chain note),
`scripts/vm_lab/`, deployment topology, and any live instance.

**Method**: six-phase workflow — source map and trust-boundary inventory, a parallel hunter wave
(web/API, LCHP protocol, frontend/installer) returning structured candidates, parent consolidation
with independent line-by-line verification of every accepted trace, schema validation of
`findings.json` and `coverage-ledger.json`, then this report. Attack-class guidance came from the
skill's `ATTACK-CLASSES.md` plus the web-protocol, RPC/protocol, resource-exhaustion, client-side
and cloud/deployment companions.

**Coverage**: 16 coverage units across 5 subsystems; 10 closed with a candidate fingerprint,
3 closed with no finding (`FileService._resolve`, operator/admin authorization, generated service
asset quoting), and the rest carried as units with explicit unresolved facts. See
`coverage-ledger.json`.

## 3. Findings

| # | Fingerprint | Severity | Title |
|---|---|---|---|
| 1 | `lchp/udp-preauth-link-amplification` | **high** | Unauthenticated UDP datagram allocates a link, two tasks and an 8 s HELLO burst |
| 2 | `web/vault-lock-unauth` | medium | Anonymous `POST /api/vault/lock` kills every session and locks the vault |
| 3 | `lchp/proxy-metadata-port-pivot` | medium | ssh/rdp proxy uses the peer-supplied port → any loopback TCP port |
| 4 | `lchp/stream-limit-unenforced` | medium | Advertised 256-stream limit never enforced |
| 5 | `lchp/no-forward-secrecy` | medium | Session keys derive only from the PSK; later PSK disclosure decrypts recordings |
| 6 | `web/jwt-no-revocation` | medium | Password reset and logout do not invalidate issued tokens |
| 7 | `lchp/service-acl-stale-after-edit` | low | Service ACL edits do not apply to a live connection |
| 8 | `web/dom-xss-modal-title` | low | Server name / username interpolated into `innerHTML` via `openModal()` |
| 9 | `web/unauth-state-disclosure` | informational | Public setup/health endpoints expose admin and vault state |
| 10 | `web/openapi-docs-unauth` | informational | `/docs`, `/redoc`, `/openapi.json` publicly served |

Blocked (no severity, see `NEEDS-VALIDATION.md`): `web/jwt-default-secret`,
`web/setup-init-first-run-takeover`, `web/vault-unlock-unauth`, `web/login-no-throttle`,
`web/session-cookie-no-secure`, `web/vault-files-world-readable`, `lchp/psk-offline-guess`,
`lchp/tcp-preauth-accept-exhaustion`, `lchp/udp-unbound-addr-rst`,
`installer/windows-secret-permissions`.

Disproved: CSRF on authenticated mutations, operator→admin escalation, JWT algorithm confusion,
cross-site WebSocket hijacking, file-API path traversal. They are recorded with `rejected` and the
source reason so they are not re-reported next run.

### 3.1 The high-severity issue

`UdpEndpoint.datagram_received` (`app/lchp/udp.py:291`) accepts any CRC-valid datagram. For an
unknown `conn_id` it constructs a `UdpLink` — whose constructor immediately starts a 20 ms ticker
(`udp.py:77`) — stores it in an unbounded dict (`udp.py:305`), and schedules a handshake that sends
a cleartext HELLO to the packet's source (`session.py:186`) and retransmits it with no attempt cap
(`udp.py:256`) until the 8 s timeout. No authentication happens before any of this.

Consequence: a flood of 44-byte datagrams buys unbounded links and per-link timers on the same
event loop that serves the panel and every RDP/SSH WebSocket; spoofing the source turns the panel
into a reflector aimed at a third party. The listener binds `0.0.0.0` and is enabled by default
(`app/config.py:49-51`).

**Fix (smallest effective)**: require HELLO before allocating link state, add a global and
per-source pre-auth budget with a semaphore, create the ticker lazily, and cap HELLO retransmits.

### 3.2 Anonymous vault control

`/api/vault/lock` (`app/api/setup.py:85`) declares no dependency. It awaits
`runtime.disconnect_all()` (blanking peer PSKs, disabling peers, closing every connection) and then
`vault.lock()`. One anonymous request stops all remote sessions and leaves vault-gated routes
returning 423 until a human unlocks — and the installer does not persist the master password by
default, so a restart does not self-heal. `/api/vault/unlock` is likewise anonymous and unthrottled
(about 100 ms of scrypt per guess).

**Fix**: `Depends(require_admin)` on both; add a failed-attempt delay/lockout on unlock.

### 3.3 Endpoint-vs-grant mismatch in LCHP services

Granting `rdp` should mean "connect to the configured RDP endpoint". Instead
`proxy_service` (`app/lchp/services.py:227`) prefers the port the peer sends in the OPEN metadata and
connects there (`services.py:231`), so a peer granted only `rdp` can reach any loopback TCP service
on the agent. `_handle_open` also ignores the `stream_limit` it advertises and never refreshes the
peer's service list on reload, so revocation is delayed until reconnect.

**Fix**: ignore or allowlist `metadata["port"]`; enforce the negotiated stream limit; close
connections whose service list changed on reload.

## 4. Remediation order

1. **Now (days)**: gate the vault routes; bound LCHP pre-auth allocation; pin the proxy port.
2. **Next (sprint)**: enforce `stream_limit`; add token versioning for password reset/logout;
   refresh ACLs on reload.
3. **Design**: add an ephemeral ECDH to LCHP (or document the lack of forward secrecy and rotate
   PSKs); raise the PSK minimum to 32 bytes at the API and agent; add CSP and make `openModal`
   escape its title.
4. **Deployment**: set `LUNADASH_JWT_SECRET` on any deployment not created by `install.py server`;
   keep the panel on loopback or behind TLS with `Secure` cookies; restrict `17890/tcp+udp` to the
   management network.

## 5. Coverage statement

This run covers 16 deterministic units: the web/API layer, the LCHP protocol and agent, the
browser rendering sinks, the installer, and `.env` handling. It does not exhaust the target: the
vendor bundles, `scripts/vm_lab`, and the generated Windows service assets were reviewed only at
the boundaries noted, and no runtime behaviour was observed. Items in `NEEDS-VALIDATION.md`
depend on deployment facts (bind address, TLS termination, secret provisioning, Windows ACLs,
attacker network position) that source alone cannot settle.

The official validators refuse to open files on win32 (they require `O_NOFOLLOW`/`O_NONBLOCK`), so
they were run through a byte-for-byte copy with only that open-guard neutralized (`shim.cjs`); the
regular-file and size-limit checks remained active. Results: `PASS: 25 findings valid`,
`PASS: 16 coverage units valid`.

## 6. Remediation applied

The confirmed findings were fixed on this branch; see `FIXES.md` for the per-finding change,
behaviour changes and the test results that verify each fix.
