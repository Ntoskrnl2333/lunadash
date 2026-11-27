// App bootstrap: decide init / unlock / login, then boot the shell.

import { api, showToast } from "./common.js";
import { DashboardView } from "./views/dashboard.js";
import { InstancesView } from "./views/instances.js";
import { UsersView } from "./views/users.js";
import { PeersView } from "./views/peers.js";
import { openVaultModal } from "./views/vault.js";

const authStage = document.getElementById("auth-stage");
const appStage = document.getElementById("app-stage");
const errBox = document.getElementById("auth-error");

let currentUser = null;
let vaultLocked = true;

const views = {
  dashboard: new DashboardView(document.getElementById("view-dashboard"), {
    getVaultLocked: () => vaultLocked,
  }),
  instances: new InstancesView(document.getElementById("view-instances")),
  lunaconn: new PeersView(document.getElementById("view-lunaconn")),
  users: new UsersView(document.getElementById("view-users")),
};
let activeView = "dashboard";

/* ---------------- auth form helpers ---------------- */

function showAuthForm(name) {
  authStage.classList.remove("d-none");
  appStage.classList.add("d-none");
  ["init", "unlock", "login"].forEach((f) => {
    document.getElementById(`form-${f}`).classList.toggle("d-none", f !== name);
  });
  errBox.classList.add("d-none");
}

function authError(msg) {
  errBox.textContent = msg;
  errBox.classList.remove("d-none");
}

async function submitInit(e) {
  e.preventDefault();
  try {
    await api("/api/setup/init", {
      method: "POST",
      body: {
        admin_username: document.getElementById("init-username").value.trim(),
        admin_password: document.getElementById("init-password").value,
        master_password: document.getElementById("init-master").value,
      },
    });
    showAuthForm("login");
  } catch (err) { authError(err.message); }
}

async function submitUnlock(e) {
  e.preventDefault();
  try {
    await api("/api/vault/unlock", {
      method: "POST",
      body: { master_password: document.getElementById("unlock-master").value },
    });
    showAuthForm("login");
  } catch (err) { authError(err.message); }
}

async function submitLogin(e) {
  e.preventDefault();
  try {
    const user = await api("/api/auth/login", {
      method: "POST",
      body: {
        username: document.getElementById("login-username").value.trim(),
        password: document.getElementById("login-password").value,
      },
    });
    await enterApp(user);
  } catch (err) { authError(err.message); }
}

/* ---------------- main app ---------------- */

async function enterApp(user) {
  currentUser = user;
  authStage.classList.add("d-none");
  appStage.classList.remove("d-none");
  document.getElementById("nav-user").textContent = user.username;
  const navUsers = document.getElementById("nav-users");
  navUsers.classList.toggle("d-none", user.role !== "admin");
  const navLunaConn = document.getElementById("nav-lunaconn");
  if (navLunaConn) navLunaConn.classList.toggle("d-none", user.role !== "admin");
  document.querySelectorAll(".btn-nav[data-view='instances'], .btn-nav[data-view='lunaconn'], .btn-nav[data-view='users']")
    .forEach((b) => b.classList.toggle("d-none", user.role !== "admin" && b.dataset.view !== "dashboard"));

  await refreshVaultBadge();
  switchView("dashboard");
  startPolling();
}

async function refreshVaultBadge() {
  try {
    const st = await api("/api/setup/status");
    vaultLocked = st.vault_initialized && !st.vault_unlocked;
  } catch { vaultLocked = true; }
  const badge = document.getElementById("vault-badge");
  if (vaultLocked) {
    badge.classList.remove("d-none");
    badge.onclick = () => openVaultModal(async (master) => {
      await api("/api/vault/unlock", { method: "POST", body: { master_password: master } });
      await refreshVaultBadge();
      showToast("凭据库已解锁", "success");
    });
  } else {
    badge.classList.add("d-none");
  }
}

function switchView(name) {
  if (activeView === name && views[name].running) return;
  const prev = views[activeView];
  if (prev && prev.stop) prev.stop();
  activeView = name;
  Object.keys(views).forEach((k) => {
    document.getElementById(`view-${k}`).classList.toggle("d-none", k !== name);
  });
  views[name].start();
  document.querySelectorAll(".btn-nav").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === name);
  });
}

/* polling is owned by each view; keep a shared tick for badge refresh */
let pollTimer = null;
function startPolling() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(refreshVaultBadge, 15000);
}

/* ---------------- theme ---------------- */

function applyTheme(theme) {
  document.documentElement.dataset.bsTheme = theme;
  localStorage.setItem("lunadash-theme", theme);
  const icon = document.getElementById("btn-theme").firstElementChild;
  icon.className = theme === "dark" ? "bi bi-sun" : "bi bi-moon-stars";
}

function initTheme() {
  const saved = localStorage.getItem("lunadash-theme") || "dark";
  applyTheme(saved);
  document.getElementById("btn-theme").onclick = () => {
    const cur = document.documentElement.dataset.bsTheme;
    applyTheme(cur === "dark" ? "light" : "dark");
  };
}

/* ---------------- wire & boot ---------------- */

async function boot() {
  initTheme();
  document.getElementById("form-init").addEventListener("submit", submitInit);
  document.getElementById("form-unlock").addEventListener("submit", submitUnlock);
  document.getElementById("form-login").addEventListener("submit", submitLogin);
  document.getElementById("btn-logout").onclick = async () => {
    await api("/api/auth/logout", { method: "POST" });
    location.reload();
  };
  document.querySelectorAll(".btn-nav").forEach((b) => {
    b.onclick = () => switchView(b.dataset.view);
  });

  let status = null;
  try { status = await api("/api/setup/status"); } catch (err) {
    showAuthForm("login");
    authError("无法连接后端：" + err.message);
    return;
  }

  // 已登录则直接进入
  try {
    const me = await api("/api/auth/me");
    await enterApp(me);
    return;
  } catch { /* not logged in */ }

  if (!status.admin_created) showAuthForm("init");
  else if (status.vault_initialized && !status.vault_unlocked) showAuthForm("unlock");
  else showAuthForm("login");
}

boot();
