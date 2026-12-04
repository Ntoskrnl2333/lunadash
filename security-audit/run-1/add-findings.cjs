// Append the two late findings and keep findings.json sorted by fingerprint.
const fs = require("fs");
const p = process.argv[2];
const a = JSON.parse(fs.readFileSync(p, "utf8"));

const xss = {
  verdict: "confirmed",
  fingerprint: "web/dom-xss-modal-title",
  title: "Admin-controlled server name and username reach innerHTML through the shared modal helper",
  description: "openModal() builds its dialog with `modalEl.innerHTML = ... <h6 class=\"modal-title\">${title}</h6>`. Two call sites pass stored free text into that parameter without escaping: instances.js:497 (`测试连接 · ${s.name}`) and users.js:137 (`编辑用户 · ${u.username}`). Server names and usernames are accepted as arbitrary 1-128 / 3-64 character strings with no charset restriction, so a name containing markup is parsed as HTML when any admin opens that dialog. The sibling dialogs are escaped (instances.js:648, users.js:70, peers.js:280), which shows the omission is accidental. Exploitation requires admin rights to plant the value, so this is an admin-to-admin / shared-admin-account boundary rather than a lower-role escalation, and it becomes a critical path the moment any lower-trust source (operator, agent, import) writes these fields.",
  root_cause: "The shared modal helper interpolates a caller-supplied title into innerHTML, and callers pass stored free text that is never escaped at that boundary.",
  intended_behavior: "A modal title is text; it must be inserted as a text node (or escaped) regardless of what the caller passes.",
  trace: [
    {
      kind: "entrypoint",
      file: "app/schemas.py",
      line: 47,
      scope: "ServerBase.name",
      description: "Server names are accepted as any 1-128 character string, with no character filtering."
    },
    {
      kind: "propagation",
      file: "static/js/views/instances.js",
      line: 497,
      scope: "InstancesView.test",
      description: "The stored server name is interpolated into the modal title without escaping."
    },
    {
      kind: "propagation",
      file: "static/js/views/users.js",
      line: 137,
      scope: "UsersView.editModal",
      description: "The stored username is interpolated into the modal title without escaping."
    },
    {
      kind: "sink",
      file: "static/js/ui.js",
      line: 12,
      scope: "openModal",
      description: "The title is concatenated into an innerHTML template and parsed as HTML."
    }
  ],
  evidence: [
    {
      file: "static/js/views/instances.js",
      line: 648,
      description: "The edit dialog escapes the same field, showing the escaping convention the test dialog missed."
    },
    {
      file: "static/js/ui.js",
      line: 3,
      description: "openModal takes title as a plain parameter and never escapes it."
    }
  ],
  conditions: [
    {
      kind: "authorization_role",
      description: "Only an admin can create or rename servers or users, so the payload must be planted by an admin (or by whoever controls the first admin account)."
    },
    {
      kind: "user_interaction",
      description: "A second admin must open the test or edit dialog for that row."
    }
  ],
  execution: {
    attacker_perspective: "An admin (or holder of a shared admin login) planting a value that another admin will open.",
    payloads: [
      "<img src=x onerror=\"fetch('/api/users',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:'backdoor',password:'Passw0rd!',role:'admin'})})\">"
    ],
    instructions: [
      "As an admin, create or rename a server (or user) with the payload as its name.",
      "Wait for another admin to open 实例 → 测试连接 for that server (or 用户 → 编辑 for that user).",
      "The markup runs in the panel origin with the victim's session, allowing authenticated API calls as that admin."
    ],
    observed_result: "Not executed (source-only run). The sink and both unescaped call sites are direct in source; the only precondition is that a stored name contains markup."
  },
  remediation: {
    strategy: "Make openModal escape the title (and any other text parameter) at the sink, and use textContent for the title node so future callers cannot reintroduce the bug.",
    code_changes: [
      {
        file_name: "static/js/ui.js",
        fixed_code: "modalEl.innerHTML = `\n  <div class=\"modal-dialog ${size}\">\n    <div class=\"modal-content\">\n      <div class=\"modal-header py-2\">\n        <h6 class=\"modal-title\"></h6>\n        ...`;\nmodalEl.querySelector(\".modal-title\").textContent = title;"
      }
    ]
  },
  severity: {
    likelihood: {
      score: "low",
      reason: "Requires admin authority to store the payload and a second admin to open the dialog."
    },
    impact: {
      score: "medium",
      reason: "Script execution in the panel origin can drive every admin API, including creating persistent admins and using an unlocked vault."
    },
    overall_severity: "low"
  },
  confidence: {
    score: "high",
    reason: "The unescaped interpolation and the innerHTML sink are both explicit; the escaped sibling calls confirm intent."
  }
};

const installPerms = {
  verdict: "needs_validation",
  fingerprint: "installer/windows-secret-permissions",
  title: "Installer applies 0600 only on POSIX, so .env and agent PSK files keep inherited Windows ACLs",
  description: "core.write_text() applies the requested mode only when os.name != 'nt', so the 0o600 used for .env (which can hold LUNADASH_JWT_SECRET and, with auto-unlock, the plaintext vault master password) and for the agent lunaconn.yaml/installer JSON (which hold the LCHP PSK) is a no-op on Windows. The files inherit whatever ACL the install directory has. backup_file() has the same POSIX-only chmod.",
  claimed_root_cause: "Sensitive installer-written files rely on a POSIX-only chmod for confidentiality and have no Windows ACL equivalent.",
  trace: [
    {
      kind: "entrypoint",
      file: "installer/core.py",
      line: 226,
      scope: "write_text",
      description: "The mode is applied only when os.name != 'nt'."
    },
    {
      kind: "propagation",
      file: "installer/server.py",
      line: 461,
      scope: "run",
      description: "The .env holding the JWT secret and optional master password is written with mode=0o600, which is ignored on Windows."
    },
    {
      kind: "sink",
      file: "installer/client.py",
      line: 677,
      scope: "run",
      description: "The agent config and sidecar holding the PSK are written with mode=0o600, likewise ignored on Windows."
    }
  ],
  evidence: [
    {
      file: "installer/server.py",
      line: 384,
      description: "LUNADASH_MASTER_PASSWORD is written into the managed env when auto-unlock is enabled."
    },
    {
      file: "installer/core.py",
      line: 264,
      description: "Backups of the same files also chmod only on POSIX."
    }
  ],
  blockers: [
    "The effective Windows ACL depends on the install directory and how it was created (inherited from C:\\, Users\\Public, a zip extraction, or a user profile), which is not in source.",
    "Whether auto-unlock is enabled (master password in .env) is an install-time choice."
  ],
  validation_plan: {
    deployment: "On the target Windows host run `icacls <install-dir>\\.env <install-dir>\\lunaconn.yaml` and check whether any principal other than the service account and Administrators has read access."
  }
};

a.push(xss, installPerms);
a.sort((x, y) => (x.fingerprint < y.fingerprint ? -1 : x.fingerprint > y.fingerprint ? 1 : 0));
fs.writeFileSync(p, JSON.stringify(a, null, 2) + "\n");
console.log("findings:", a.length);
