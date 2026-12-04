// Generate coverage-ledger.json with RFC 3986-encoded coverage ids.
const fs = require("fs");

const enc = (s) =>
  encodeURIComponent(s).replace(/[!*'()]/g, (c) => "%" + c.charCodeAt(0).toString(16).toUpperCase());

const UNITS = [
  {
    surface: "app/api/setup.py#POST /api/vault/lock",
    boundary: "app/api/setup.py#vault_lock",
    subsystem: "app/api",
    attack_class: "Access control",
    starting_paths: ["app/api/setup.py", "app/lchp/runtime.py", "app/security.py"],
    checks: [{ invariant: "Vault lock is a process-global teardown and must require an authenticated principal", result: "No dependency on the route; anonymous call reaches disconnect_all() and vault.lock()", paths: ["app/api/setup.py", "app/lchp/runtime.py", "app/security.py"] }],
    status: "candidate",
    fingerprints: ["web/vault-lock-unauth"],
    unresolved: []
  },
  {
    surface: "app/api/setup.py#POST /api/vault/unlock",
    boundary: "app/security.py#Vault.unlock",
    subsystem: "app/api",
    attack_class: "Cryptography and secrets",
    starting_paths: ["app/api/setup.py", "app/security.py"],
    checks: [{ invariant: "Master-password verification must be throttled and restricted to operators", result: "Anonymous endpoint with no rate limit; scrypt n=2^15 runs per attempt", paths: ["app/api/setup.py", "app/security.py"] }],
    status: "candidate",
    fingerprints: ["web/vault-unlock-unauth"],
    unresolved: ["Deployed master-password entropy and panel reachability are not in source"]
  },
  {
    surface: "app/api/setup.py#POST /api/setup/init",
    boundary: "app/api/setup.py#setup_init",
    subsystem: "app/api",
    attack_class: "Access control",
    starting_paths: ["app/api/setup.py", "installer/server.py"],
    checks: [{ invariant: "First-run bootstrap must be bound to the operator, not to any caller", result: "Guard is only 'no admin row exists'; check-then-act window plus deliberate installer deferral", paths: ["app/api/setup.py", "installer/server.py"] }],
    status: "candidate",
    fingerprints: ["web/setup-init-first-run-takeover"],
    unresolved: ["Exposure window before first setup is a deployment fact"]
  },
  {
    surface: "app/api/setup.py#GET /api/setup/status",
    boundary: "app/api/setup.py#setup_status",
    subsystem: "app/api",
    attack_class: "Feature abuse and data leakage",
    starting_paths: ["app/api/setup.py", "app/main.py"],
    checks: [{ invariant: "Security state should not be anonymous after setup", result: "admin_created/vault_initialized/vault_unlocked returned without authentication", paths: ["app/api/setup.py", "app/main.py"] }],
    status: "candidate",
    fingerprints: ["web/unauth-state-disclosure", "web/openapi-docs-unauth"],
    unresolved: []
  },
  {
    surface: "app/api/auth.py#POST /api/auth/login",
    boundary: "app/deps.py#get_current_user",
    subsystem: "app/api",
    attack_class: "Cryptography and secrets",
    starting_paths: ["app/api/auth.py", "app/security.py", "app/deps.py"],
    checks: [
      { invariant: "Session issuance must be throttled and tokens revocable", result: "No rate limit; password reset and logout do not invalidate tokens", paths: ["app/api/auth.py", "app/api/users.py", "app/security.py"] },
      { invariant: "Cookie must be transport-scoped when the panel is served over HTTP", result: "HttpOnly and SameSite=Lax set, Secure omitted", paths: ["app/api/auth.py", "app/main.py"] }
    ],
    status: "candidate",
    fingerprints: ["web/jwt-no-revocation", "web/login-no-throttle", "web/session-cookie-no-secure"],
    unresolved: ["TLS termination and password strength are deployment facts"]
  },
  {
    surface: "app/deps.py#get_current_user",
    boundary: "app/security.py#decode_token",
    subsystem: "app/api",
    attack_class: "Access control",
    starting_paths: ["app/security.py", "app/deps.py", "app/config.py"],
    checks: [
      { invariant: "Token signature must use a deployment-unique key", result: "Fallback key is a public literal; installer deployments override it", paths: ["app/config.py", "app/security.py", "installer/server.py"] },
      { invariant: "Header algorithm must not be trusted", result: "Header ignored; HMAC-SHA256 always recomputed", paths: ["app/security.py"] },
      { invariant: "Role must come from the database, not the claim", result: "require_admin reads User.role", paths: ["app/deps.py"] }
    ],
    status: "candidate",
    fingerprints: ["web/jwt-default-secret"],
    unresolved: ["Whether LUNADASH_JWT_SECRET is set on the deployment"]
  },
  {
    surface: "app/api/users.py#PATCH /api/users/{user_id}",
    boundary: "app/api/users.py#update_user",
    subsystem: "app/api",
    attack_class: "Access control",
    starting_paths: ["app/api/users.py", "app/deps.py", "app/api/servers.py"],
    checks: [
      { invariant: "Admin-only routes must not be reachable by operators", result: "require_admin present on users/servers/peers routers; DB role used", paths: ["app/api/users.py", "app/api/servers.py", "app/api/peers.py"] },
      { invariant: "Server grants must bound every server-scoped route", result: "can_access_server enforced via get_server_or_403 on files/dashboard/metrics/websockets", paths: ["app/deps.py", "app/api/files.py", "app/api/metrics.py", "app/api/lunaconn.py"] }
    ],
    status: "covered",
    fingerprints: [],
    unresolved: []
  },
  {
    surface: "app/security.py#Vault.init",
    boundary: "app/security.py#Vault.init",
    subsystem: "app/security",
    attack_class: "Cryptography and secrets",
    starting_paths: ["app/security.py", "app/config.py", "app/db.py", "installer/server.py"],
    checks: [{ invariant: "Vault salt/verifier and credential DB must be owner-only", result: "vault.json and sqlite file created with default umask; installer only chmods its own files", paths: ["app/security.py", "app/config.py", "app/db.py", "installer/server.py"] }],
    status: "candidate",
    fingerprints: ["web/vault-files-world-readable"],
    unresolved: ["Host umask/ACL decides the effective mode"]
  },
  {
    surface: "app/lchp/udp.py#datagram_received",
    boundary: "app/lchp/supervisor.py#_accept",
    subsystem: "app/lchp",
    attack_class: "Wildcard",
    starting_paths: ["app/lchp/udp.py", "app/lchp/supervisor.py", "app/lchp/session.py"],
    checks: [
      { invariant: "Unauthenticated UDP input must not allocate unbounded links or tasks", result: "Any datagram with a new conn_id creates a link, a ticker task and an 8 s handshake", paths: ["app/lchp/udp.py", "app/lchp/supervisor.py"] },
      { invariant: "UDP packets must be bound to the peer address", result: "conn_id-only routing; F_RST closes links from any source", paths: ["app/lchp/udp.py", "app/lchp/protocol.py"] }
    ],
    status: "candidate",
    fingerprints: ["lchp/udp-preauth-link-amplification", "lchp/udp-unbound-addr-rst"],
    unresolved: ["On-path attacker position and L2 segment are deployment facts"]
  },
  {
    surface: "app/lchp/tcp.py#listen_tcp",
    boundary: "app/lchp/supervisor.py#_accept",
    subsystem: "app/lchp",
    attack_class: "Wildcard",
    starting_paths: ["app/lchp/tcp.py", "app/lchp/supervisor.py"],
    checks: [{ invariant: "Inbound TCP admission must be bounded before authentication", result: "Per-connection reader task plus 8 s handshake slot; inbox queue unbounded", paths: ["app/lchp/tcp.py", "app/lchp/supervisor.py"] }],
    status: "candidate",
    fingerprints: ["lchp/tcp-preauth-accept-exhaustion"],
    unresolved: ["Process fd limit and network exposure are deployment facts"]
  },
  {
    surface: "app/lchp/session.py#_handle_open",
    boundary: "app/lchp/session.py#PeerConnection.handshake",
    subsystem: "app/lchp",
    attack_class: "Access control",
    starting_paths: ["app/lchp/session.py", "app/lchp/crypto.py", "app/schemas.py"],
    checks: [
      { invariant: "Advertised stream limit must be enforced", result: "stream_limit 256 never compared; OPEN always accepted", paths: ["app/lchp/session.py"] },
      { invariant: "Session keys must not be derivable from the long-term PSK alone", result: "HKDF(psk, transcript) with no ephemeral input", paths: ["app/lchp/session.py", "app/lchp/crypto.py"] },
      { invariant: "PSK policy must resist offline guessing", result: "8-byte minimum; one HMAC per guess; AUTH sent before verifying the peer", paths: ["app/schemas.py", "app/lchp/crypto.py", "app/lchp/session.py", "agents/lunaconn_agent.py"] }
    ],
    status: "candidate",
    fingerprints: ["lchp/stream-limit-unenforced", "lchp/no-forward-secrecy", "lchp/psk-offline-guess"],
    unresolved: ["Deployed PSK entropy and capture position are deployment facts"]
  },
  {
    surface: "app/lchp/services.py#proxy_service",
    boundary: "app/lchp/session.py#_handle_open",
    subsystem: "app/lchp",
    attack_class: "Access control",
    starting_paths: ["app/lchp/services.py", "app/lchp/session.py"],
    checks: [{ invariant: "Service grant must pin the destination endpoint", result: "metadata['port'] overrides the configured port with no allowlist", paths: ["app/lchp/services.py", "app/lchp/session.py"] }],
    status: "candidate",
    fingerprints: ["lchp/proxy-metadata-port-pivot"],
    unresolved: []
  },
  {
    surface: "app/lchp/services.py#FileService._resolve",
    boundary: "app/lchp/services.py#_resolve",
    subsystem: "app/lchp",
    attack_class: "Resource and file handling",
    starting_paths: ["app/lchp/services.py", "app/api/files.py"],
    checks: [{ invariant: "File operations must stay inside configured roots", result: "resolve() + relative_to(root) rejects traversal, absolute, drive, UNC and symlink escapes", paths: ["app/lchp/services.py", "app/api/files.py"] }],
    status: "covered",
    fingerprints: [],
    unresolved: []
  },
  {
    surface: "app/lchp/supervisor.py#reload_peers",
    boundary: "app/lchp/supervisor.py#upsert_peer",
    subsystem: "app/lchp",
    attack_class: "Business logic",
    starting_paths: ["app/lchp/supervisor.py", "app/lchp/runtime.py", "app/api/peers.py"],
    checks: [{ invariant: "An ACL change must apply to live connections", result: "Upsert replaces the registry object; the connection keeps the old PeerConfig", paths: ["app/lchp/supervisor.py", "app/lchp/runtime.py", "app/lchp/session.py"] }],
    status: "candidate",
    fingerprints: ["lchp/service-acl-stale-after-edit"],
    unresolved: []
  },
  {
    surface: "static/js/views/dashboard.js#buildCard",
    boundary: "static/js/common.js#el",
    subsystem: "static/js",
    attack_class: "Injection",
    starting_paths: ["static/js/ui.js", "static/js/views/instances.js", "static/js/views/users.js"],
    checks: [{ invariant: "Stored names must render as text wherever the UI builds HTML", result: "openModal interpolates title into innerHTML; instances.js:497 and users.js:137 pass unescaped admin-controlled names while sibling dialogs escape them", paths: ["static/js/ui.js", "static/js/views/instances.js", "static/js/views/users.js"] }],
    status: "candidate",
    fingerprints: ["web/dom-xss-modal-title"],
    unresolved: []
  },
  {
    surface: "installer/server.py#_resolve_jwt",
    boundary: "installer/core.py#write_text",
    subsystem: "installer",
    attack_class: "Cryptography and secrets",
    starting_paths: ["installer/server.py", "installer/core.py", "installer/client.py", "installer/service_assets.py"],
    checks: [
      { invariant: "Installer-generated secrets must be random and stored owner-only", result: "48-byte random JWT secret; POSIX mode 0600 for .env and agent YAML; master password not persisted by default", paths: ["installer/server.py", "installer/core.py", "installer/client.py"] },
      { invariant: "The same secret protection must hold on Windows", result: "mode is applied only when os.name != 'nt', so .env and PSK files inherit directory ACLs on Windows", paths: ["installer/core.py", "installer/client.py"] },
      { invariant: "Generated service assets must not inject operator paths into a shell", result: "Renderers quote per argument (_systemd_quote, shlex.quote, _ps_quote); no injection found", paths: ["installer/service_assets.py"] }
    ],
    status: "candidate",
    fingerprints: ["installer/windows-secret-permissions"],
    unresolved: ["Effective Windows ACL on the install directory"]
  }
];

const units = UNITS.map((u) => {
  const canonical_refs = {
    surface: u.surface,
    boundary: u.boundary,
    subsystem: u.subsystem,
    attack_class: "ATTACK-CLASSES.md#" + u.attack_class
  };
  const coverage_id = ["surface", "boundary", "subsystem", "attack_class"]
    .map((k) => enc(canonical_refs[k]))
    .join("::");
  return {
    coverage_id,
    canonical_refs,
    surface: u.surface,
    boundary: u.boundary,
    subsystem: u.subsystem,
    attack_class: u.attack_class,
    starting_paths: u.starting_paths,
    ordinary_attack_class_block: canonical_refs.attack_class,
    selected_companion_blocks: [
      "WEB-PROTOCOL-AND-AUTH.md#Core discipline",
      "PROTOCOLS-RPC-AND-MESSAGING.md#Core discipline",
      "RESOURCE-EXHAUSTION-AND-AVAILABILITY.md#Core discipline",
      "CLIENT-SIDE.md#Core discipline",
      "CLOUD-AND-DEPLOYMENT.md#Core discipline"
    ],
    excluded_blocks: [],
    prior_status: "none",
    attempts: [],
    wave: 1,
    status: u.status,
    agent_id: u.status === "planned" ? null : "hunt-lead",
    reviewed_paths: u.checks.flatMap((c) => c.paths).filter((v, i, a) => a.indexOf(v) === i),
    local_checks: u.checks.map((c) => ({
      agent_id: "hunt-lead",
      reviewed_paths: c.paths,
      invariant: c.invariant,
      method: "source",
      result: c.result,
      artifact: null
    })),
    result_fingerprints: u.fingerprints,
    unresolved: u.unresolved,
    hardening: []
  };
});

units.sort((a, b) => (a.coverage_id < b.coverage_id ? -1 : a.coverage_id > b.coverage_id ? 1 : 0));
const ids = new Set();
for (const u of units) {
  if (ids.has(u.coverage_id)) throw new Error("duplicate coverage id " + u.coverage_id);
  ids.add(u.coverage_id);
}
fs.writeFileSync(process.argv[2], JSON.stringify(units, null, 2) + "\n");
console.log(`wrote ${units.length} units`);
