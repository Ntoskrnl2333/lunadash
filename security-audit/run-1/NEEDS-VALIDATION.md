# Needs validation

These are source-grounded boundary hypotheses whose decisive fact is outside the repository or
cannot be observed without an isolated runtime. They carry **no severity** and are not findings until
validated. Each lists the exact blocker and the smallest safe check.

| Fingerprint | What source shows | Decisive missing fact |
|---|---|---|
| `web/jwt-default-secret` | `jwt_secret` falls back to a public literal; tokens are signed and verified with it (`app/config.py:38`, `app/security.py:60,75`) | Whether the deployment sets `LUNADASH_JWT_SECRET` |
| `web/setup-init-first-run-takeover` | `/api/setup/init` is public and guarded only by "no admin row"; the installer deliberately defers admin creation (`app/api/setup.py:49-70`, `installer/server.py:274`) | Whether anyone can reach the panel before setup completes |
| `web/vault-unlock-unauth` | Anonymous, unthrottled master-password check with scrypt per attempt (`app/api/setup.py:75`, `app/security.py:120-136`) | Panel reachability + master-password entropy |
| `web/login-no-throttle` | No rate limit/lockout; bcrypt only for existing users (`app/api/auth.py:18`, `app/security.py:31`) | Account password policy + reachability |
| `web/session-cookie-no-secure` | Cookie sets `httponly`/`samesite` but not `secure`; app serves plain HTTP (`app/api/auth.py:26-34`, `app/main.py:71`) | Whether TLS is terminated in front of the panel |
| `web/vault-files-world-readable` | `vault.json` and SQLite created with default umask (`app/security.py:116`, `app/config.py:34`, `app/db.py:16`) | Host umask/ACLs and presence of other local users |
| `lchp/psk-offline-guess` | PSK minimum 8 chars at the API and agent; one HMAC per guess; AUTH sent before verifying (`app/schemas.py:103,117`, `agents/lunaconn_agent.py:48`) | Entropy of the deployed PSK |
| `lchp/tcp-preauth-accept-exhaustion` | 8 s handshake slot per accept; unbounded `asyncio.Queue` inbox (`app/lchp/tcp.py:30,115`, `app/lchp/supervisor.py:168`) | Process fd/handle limit + exposure |
| `lchp/udp-unbound-addr-rst` | `feed_packet` ignores the source address; `F_RST` closes the link (`app/lchp/udp.py:128-131`) | Whether an attacker can observe/sniff LCHP traffic |
| `installer/windows-secret-permissions` | `mode=0o600` applied only when `os.name != "nt"` (`installer/core.py:226`) | Effective Windows ACL on the install directory |

## How to close each one

**`web/jwt-default-secret`**
- Local: in a disposable checkout with no `.env`, start the app with an isolated `LUNADASH_HOME`,
  sign a token with the literal secret for `sub=1`, and call `/api/auth/me`.
- Deployment: confirm `.env` (or the service environment) contains a random `LUNADASH_JWT_SECRET`.
  `install.py server` generates one (`installer/server.py:257-263`); manual launches do not.

**`web/setup-init-first-run-takeover`**
- Local: empty `LUNADASH_HOME`, loopback bind, POST `/api/setup/init` from a second local account.
- Deployment: confirm first-run setup is completed before the service is exposed, or that the
  listener is loopback-only.

**`web/vault-unlock-unauth` / `web/login-no-throttle`**
- Local: time N unauthenticated attempts against fixture data; confirm no delay, lockout or
  per-source cap. Measure existing-vs-unknown username timing for the enumeration note.
- Deployment: ask whether the panel sits behind a proxy that rate-limits, and what password policy
  applies.

**`web/session-cookie-no-secure`**
- Deployment: confirm the panel is reachable only over HTTPS and the backend port is not directly
  reachable. If TLS is added, set `secure=True` on the cookie.

**`web/vault-files-world-readable`**
- Local (POSIX, umask 022): initialize the vault and `stat` `data/vault.json`, `data/lunadash.db`.
- Deployment: `stat -c '%a %U %n' <data-dir>/vault.json <data-dir>/lunadash.db`.

**`lchp/psk-offline-guess`**
- Local: one handshake with a fixture PSK; brute-force the captured AUTH proof for a short PSK.
- Deployment: ask how PSKs were generated (installer-generated 32-byte values make this
  infeasible; hand-typed values may not).

**`lchp/tcp-preauth-accept-exhaustion`**
- Local: open idle TCP connections to a fixture supervisor and watch task/fd growth.
- Deployment: report the service fd limit and whether `17890/tcp` is reachable beyond a trusted
  network.

**`lchp/udp-unbound-addr-rst`**
- Local: two loopback namespaces, establish a UDP link, inject `F_RST` with the observed `conn_id`
  from a different source address.
- Deployment: ask whether LCHP endpoints share an untrusted L2 segment.

**`installer/windows-secret-permissions`**
- Deployment: `icacls <install-dir>\.env <install-dir>\lunaconn.yaml` and check for non-service
  readers. If exposed, apply an explicit DACL (or move secrets to DPAPI / a credential store).
