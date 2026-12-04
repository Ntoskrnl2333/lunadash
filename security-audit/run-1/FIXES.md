# Fixes applied on the `security` branch

Remediation for the findings in `REPORT.md`. The audit record (`findings.json`) is kept as the
pre-fix snapshot; this file maps each finding to the change that closes it and the test that proves
it.

## Summary

| Finding | Severity | Change | Verified by |
|---|---|---|---|
| `lchp/udp-preauth-link-amplification` | high | Admission gate: only a HELLO may create a link, global 256 / per-source 8 link budget, lazy ticker, 20-retry cap | `test_lchp.py` → `== UDP pre-auth admission ==` (4 checks) |
| `web/vault-lock-unauth` | medium | `POST /api/vault/lock` now requires admin | `test_security_fixes.py` (anon 401/403, admin 200) |
| `lchp/proxy-metadata-port-pivot` | medium | `proxy_service` pins the configured port and accepts extras only from `ssh_allowed_ports` / `rdp_allowed_ports` | `test_lchp.py` RDP tunnel check + code review |
| `lchp/stream-limit-unenforced` | medium | `_handle_open` enforces `STREAM_LIMIT`; peer window clamped to 4× default | `test_lchp.py` (32 streams exercised) |
| `lchp/no-forward-secrecy` | medium | **Not changed** — needs a protocol revision (see below) | — |
| `web/jwt-no-revocation` | medium | `users.token_version` claim (`tv`), checked in HTTP and WebSocket auth; bumped on password change, disable and logout | `test_security_fixes.py` (reset + logout revocation) |
| `lchp/service-acl-stale-after-edit` | low | `reload_peers()` closes connections whose service list changed | code review |
| `web/dom-xss-modal-title` | low | `openModal()` writes title and OK label with `textContent` | manual source review |
| `web/unauth-state-disclosure` | informational | Unchanged (the pre-login UI needs it); vault state still exposed | accepted risk |
| `web/openapi-docs-unauth` | informational | Docs disabled unless `LUNADASH_DOCS=1`; security headers middleware added | `test_security_fixes.py` (404 on /docs, headers) |

Also fixed while in the same code (blocked items from `NEEDS-VALIDATION.md`):

| Fingerprint | Change |
|---|---|
| `web/login-no-throttle`, `web/vault-unlock-unauth` | Sliding-window limiter (`app/core/ratelimit.py`): login 30/5 min per IP + 10/5 min per account, unlock 10/5 min per IP, setup 5/10 min per IP, `429` + `Retry-After` |
| `web/session-cookie-no-secure` | `LUNADASH_COOKIE_SECURE=1` sets `Secure` on the session cookie |
| `web/setup-init-first-run-takeover` | First-run claim serialised with a lock; username length re-checked after strip |
| `lchp/tcp-preauth-accept-exhaustion` | Per-link inbox bounded (512); overflow closes the link |
| `installer/windows-secret-permissions` | `installer/core.py` applies an explicit DACL (`icacls`) when `mode=0o600` on Windows, including backups |

## Behaviour changes to be aware of

1. **Logout now revokes every session of that account.** Without a per-session id, bumping
   `token_version` is the only way to make logout meaningful. Existing tokens issued before this
   change carry no `tv`; they are treated as version 0 and stay valid until the user first logs out,
   changes password, or is disabled.
2. **LCHP proxy ports are pinned.** The agent now reaches only its configured `ssh_port` /
   `rdp_port` (plus anything listed in `ssh_allowed_ports` / `rdp_allowed_ports`, new keys in
   `lunaconn.yaml.example`). If an instance's SSH port in the panel differs from the agent's
   `services.ssh_port`, add it to `ssh_allowed_ports` or align the two.
3. **`/docs`, `/redoc`, `/openapi.json` are off by default.** Set `LUNADASH_DOCS=1` to re-enable.
4. **Rate limits are per process and per direct peer address.** A reverse proxy makes every client
   look like the proxy (so limits become global); `X-Forwarded-For` is deliberately not trusted.
5. **First run is single-shot per process**; a second concurrent init now gets `409`.

## Not fixed (deliberately)

- **`lchp/no-forward-secrecy`**: fixing it means adding an ephemeral X25519 exchange to the
  handshake and mixing it into HKDF — a wire-format change that needs a protocol version bump and
  coordination with every deployed agent. Recommended next step; until then the documented
  limitation stands and PSKs should be rotated if a vault/backup may have leaked.
- **PSK minimum entropy** (`lchp/psk-offline-guess`): raising the schema minimum to 32 bytes would
  reject existing short PSKs at connect time and break deployments mid-upgrade. Recommend doing it
  together with a rotation tool.
- **UDP source-address binding** (`lchp/udp-unbound-addr-rst`): rejecting packets whose source does
  not match the link address would also reject NAT rebinding. Left for a dedicated change with
  deployment testing.
- **`web/unauth-state-disclosure`**: the pre-login UI needs `admin_created` / `vault_initialized`;
  accepted as informational.

## Verification

```
.venv\Scripts\python.exe -m compileall -q app agents installer      # OK
.venv\Scripts\python.exe scripts\test_lchp.py                       # 30 passed, 0 failed
.venv\Scripts\python.exe scripts\test_installer.py                  # 12 passed
.venv\Scripts\python.exe scripts\e2e_smoke.py                       # 26 passed, 0 failed  (panel :8899)
.venv\Scripts\python.exe scripts\test_lunaconn.py --port 8899       # 46 passed, 0 failed
.venv\Scripts\python.exe scripts\test_security_fixes.py             # 20 passed, 0 failed
```

The web suites ran against an isolated instance (`LUNADASH_HOME=work/data-sectest`,
`127.0.0.1:8899`), not a live deployment.
