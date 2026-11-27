// User management view (admin).

import { api, el, escapeHtml, showToast } from "../common.js";
import { createPicker } from "../components/picker.js";
import { openModal, modalErrorBox } from "../ui.js";

export class UsersView {
  constructor(root) {
    this.root = root;
    this.users = [];
    this.servers = [];
  }

  start() { this.refresh(); }

  stop() {}

  async refresh() {
    try {
      const [users, servers] = await Promise.all([api("/api/users"), api("/api/servers")]);
      this.users = users;
      this.servers = servers;
      this.render();
    } catch (err) {
      this.root.innerHTML = `<div class="alert alert-danger">加载失败：${escapeHtml(err.message)}</div>`;
    }
  }

  render() {
    this.root.innerHTML = "";
    const head = el("div", { class: "d-flex justify-content-between align-items-center mb-3" },
      el("h5", { class: "mb-0" }, "用户管理"),
      el("button", { class: "btn btn-primary btn-sm", onclick: () => this.editModal(null) },
        el("i", { class: "bi bi-person-plus me-1" }), "添加用户"),
    );
    const table = el("table", { class: "table table-hover align-middle" },
      el("thead", {},
        el("tr", {}, ["用户名", "角色", "状态", "授权服务器", "操作"].map((h) => el("th", { class: "small" }, h))),
      ),
      el("tbody", {}, ...this.users.map((u) => this.row(u))),
    );
    this.root.append(head, el("div", { class: "card" }, el("div", { class: "table-responsive" }, table)));
  }

  row(u) {
    const serverNames = (u.server_ids || [])
      .map((id) => this.servers.find((s) => s.id === id))
      .filter(Boolean)
      .map((s) => s.name);
    return el("tr", {},
      el("td", {}, el("strong", {}, u.username)),
      el("td", {}, el("span", { class: `badge ${u.role === "admin" ? "text-bg-danger" : "text-bg-secondary"}` }, u.role === "admin" ? "管理员" : "操作员")),
      el("td", {}, el("span", { class: `status-dot ${u.enabled ? "on" : "off"} me-1` }), el("span", { class: "small" }, u.enabled ? "启用" : "禁用")),
      el("td", { class: "small text-secondary" }, u.role === "admin" ? "全部服务器" : (serverNames.join("、") || "—")),
      el("td", {},
        el("div", { class: "btn-group btn-group-sm" },
          el("button", { class: "btn btn-outline-primary", title: "编辑", onclick: () => this.editModal(u) },
            el("i", { class: "bi bi-pencil" })),
          el("button", { class: "btn btn-outline-danger btn-delete-user", title: "删除用户", onclick: () => this.del(u) },
            el("i", { class: "bi bi-trash" })),
        ),
      ),
    );
  }

  async del(u) {
    const err = modalErrorBox();
    const body = el("div", {},
      err,
      el("p", { class: "mb-0" }, `确定删除用户「${escapeHtml(u.username)}」？其服务器授权会一并移除，不可恢复。`),
    );
    await openModal({
      title: "删除用户",
      body,
      okText: "删除",
      danger: true,
      onOk: async () => {
        await api(`/api/users/${u.id}`, { method: "DELETE" });
        showToast(`用户「${u.username}」已删除`, "success");
        this.refresh();
      },
    });
  }

  editModal(u) {
    const err = modalErrorBox();
    const isEdit = !!u;
    const mk = (label, value) => el("div", { class: "mb-2" },
      el("label", { class: "form-label small mb-1" }, label),
      el("input", { class: "form-control form-control-sm", value }),
    );
    const username = mk("用户名", u?.username || "");
    const password = mk(isEdit ? "新密码（留空不修改）" : "密码", "");
    password.querySelector("input").type = "password";
    const roleSel = el("select", { class: "form-select form-select-sm" },
      ["operator", "admin"].map((r) => el("option", { value: r, selected: u?.role === r || (!u && r === "operator") }, r === "admin" ? "管理员" : "操作员")),
    );
    const enabledSel = el("select", { class: "form-select form-select-sm" },
      [el("option", { value: "1", selected: u?.enabled !== false }, "启用"), el("option", { value: "0", selected: u?.enabled === false }, "禁用")],
    );
    // server grants (operators only) — searchable multi-select picker
    const grantWrap = el("div", {});
    let serverPicker = null;
    const grantHint = el("div", { class: "text-secondary small mb-1" }, "管理员自动拥有全部服务器权限");
    const rebuild = () => {
      grantWrap.innerHTML = "";
      if (serverPicker) { serverPicker.destroy(); serverPicker = null; }
      grantWrap.append(grantHint);
      if (roleSel.value !== "operator") return;
      serverPicker = createPicker({
        items: this.servers.map((s) => ({
          value: s.id,
          label: s.name,
          sublabel: [s.host || s.peer?.endpoints?.[0] || "LunaConn", `#${s.id}`].join(" · "),
        })),
        value: u?.server_ids || [],
        multiple: true,
        placeholder: "搜索并选择实例…",
        searchPlaceholder: "搜索实例名称 / ID / IP…",
        emptyText: "没有可授权的实例",
      });
      grantWrap.append(
        el("div", { class: "small text-secondary mb-1" }, "授权服务器："),
        serverPicker.el,
      );
    };
    roleSel.onchange = rebuild;
    rebuild();

    const body = el("div", {},
      err, username, password,
      el("div", { class: "mb-2" }, el("label", { class: "form-label small mb-1" }, "角色"), roleSel),
      isEdit ? el("div", { class: "mb-2" }, el("label", { class: "form-label small mb-1" }, "状态"), enabledSel) : null,
      el("div", { class: "mb-2" }, grantWrap),
    );
    openModal({
      title: isEdit ? `编辑用户 · ${u.username}` : "添加用户",
      body,
      okText: "保存",
      onOk: async () => {
        const payload = {
          username: username.querySelector("input").value.trim(),
          role: roleSel.value,
          server_ids: (roleSel.value === "operator" && serverPicker) ? serverPicker.getValue() : [],
        };
        const pwd = password.querySelector("input").value;
        if (!isEdit) {
          if (!payload.username) { err.textContent = "用户名必填"; err.classList.remove("d-none"); return false; }
          if (pwd.length < 8) { err.textContent = "密码至少 8 位"; err.classList.remove("d-none"); return false; }
          payload.password = pwd;
          await api("/api/users", { method: "POST", body: payload });
        } else {
          const patch = { role: payload.role, server_ids: payload.server_ids };
          if (pwd) patch.password = pwd;
          patch.enabled = enabledSel.value === "1";
          await api(`/api/users/${u.id}`, { method: "PATCH", body: patch });
        }
        this.refresh();
      },
    });
  }
}
