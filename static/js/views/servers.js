// Server management view (admin CRUD).

import { api, el, escapeHtml, KIND_BADGE } from "../common.js";
import { openModal, modalErrorBox } from "../ui.js";

export class ServersView {
  constructor(root) {
    this.root = root;
    this.servers = [];
    this.users = [];
  }

  start() { this.refresh(); }

  stop() {}

  async refresh() {
    try {
      const [servers, users] = await Promise.all([api("/api/servers"), api("/api/users")]);
      this.servers = servers;
      this.users = users;
      this.render();
    } catch (err) {
      this.root.innerHTML = `<div class="alert alert-danger">加载失败：${escapeHtml(err.message)}</div>`;
    }
  }

  render() {
    this.root.innerHTML = "";
    const head = el("div", { class: "d-flex justify-content-between align-items-center mb-3" },
      el("h5", { class: "mb-0" }, "服务器管理"),
      el("button", { class: "btn btn-primary btn-sm", onclick: () => this.editModal(null) },
        el("i", { class: "bi bi-plus-lg me-1" }), "添加服务器"),
    );
    const table = el("table", { class: "table table-hover align-middle" },
      el("thead", {},
        el("tr", {},
          ["名称", "地址", "类型", "分组", "连接器", "状态", "授权用户", "操作"].map((h) => el("th", { class: "small" }, h)),
        ),
      ),
      el("tbody", {}, ...this.servers.map((s) => this.row(s))),
    );
    this.root.append(head, el("div", { class: "card" }, el("div", { class: "table-responsive" }, table)));
  }

  row(s) {
    const badge = KIND_BADGE[s.kind] || "text-bg-secondary";
    const who = s.allowed_user_ids && s.allowed_user_ids.length
      ? s.allowed_users?.map((u) => u.username).join("、")
      : (s.kind === "mock" ? "演示节点" : "仅管理员");
    return el("tr", {},
      el("td", {}, el("strong", {}, s.name)),
      el("td", { class: "small text-secondary" }, `${s.host || "—"}:${s.port}`),
      el("td", {}, el("span", { class: `badge ${badge}` }, s.kind)),
      el("td", { class: "small" }, s.group || "—"),
      el("td", { class: "small" }, s.connector),
      el("td", {},
        el("span", { class: `status-dot ${s.online ? "on" : "off"} me-1` }),
        el("span", { class: `small ${s.online ? "" : "text-danger"}` }, s.online ? "在线" : "离线"),
      ),
      el("td", { class: "small" }, who),
      el("td", {},
        el("div", { class: "btn-group btn-group-sm" },
          el("button", { class: "btn btn-outline-secondary", title: "测试连接", onclick: () => this.test(s) },
            el("i", { class: "bi bi-plug" })),
          el("button", { class: "btn btn-outline-primary", title: "编辑", onclick: () => this.editModal(s) },
            el("i", { class: "bi bi-pencil" })),
          el("button", { class: "btn btn-outline-danger", title: "删除", onclick: () => this.del(s) },
            el("i", { class: "bi bi-trash" })),
        ),
      ),
    );
  }

  async test(s) {
    const box = modalErrorBox();
    const status = el("div", { class: "small" }, "测试中…");
    openModal({ title: `测试连接 · ${s.name}`, body: el("div", {}, status, box), okText: "关闭", onOk: () => true });
    try {
      const r = await api(`/api/servers/${s.id}/test`, { method: "POST", body: {} });
      status.className = r.ok ? "small text-success" : "small text-danger";
      status.textContent = r.detail || (r.ok ? "OK" : "失败");
    } catch (err) {
      status.textContent = "";
      box.textContent = err.message;
      box.classList.remove("d-none");
    }
  }

  async del(s) {
    const res = await openModal({
      title: "删除服务器",
      body: el("div", {}, el("p", { class: "mb-0" }, `确定删除服务器「${escapeHtml(s.name)}」？此操作不可撤销。`)),
      okText: "删除",
      danger: true,
    });
    if (!res) return;
    await api(`/api/servers/${s.id}`, { method: "DELETE" });
    this.refresh();
  }

  editModal(s) {
    const err = modalErrorBox();
    const isEdit = !!s;
    const f = (label, value = "") => el("div", { class: "mb-2" },
      el("label", { class: "form-label small mb-1" }, label),
      el("input", { class: "form-control form-control-sm", value }),
    );
    const nameInput = f("名称 *", s?.name || "");
    const hostInput = f("主机 / IP", s?.host || "");
    const portInput = f("端口", s?.port || (s?.kind === "windows" ? 5985 : 22));
    const groupInput = f("分组", s?.group || "");
    const kindSel = el("select", { class: "form-select form-select-sm" },
      ["linux", "windows", "mock"].map((k) => el("option", { value: k, selected: s?.kind === k || (!s && k === "linux") }, k)),
    );
    const connSel = el("select", { class: "form-select form-select-sm" },
      ["ssh", "winrm", "docker", "mock"].map((c) => el("option", { value: c, selected: s?.connector === c || (!s && c === "ssh") }, c)),
    );
    const syncConn = () => {
      if (kindSel.value === "mock") {
        connSel.value = "mock";
        connSel.disabled = true;
      } else {
        connSel.disabled = false;
        if (connSel.value === "mock") connSel.value = s?.connector || "ssh";
      }
    };
    kindSel.onchange = syncConn;
    syncConn();
    const userChecks = el("div", {},
      ...this.users.filter((u) => u.role === "operator").map((u) => {
        const checked = s?.allowed_user_ids?.includes(u.id);
        return el("div", { class: "form-check" },
          el("input", { type: "checkbox", class: "form-check-input", id: `grant-${u.id}`, checked: !!checked }),
          el("label", { class: "form-check-label small", for: `grant-${u.id}` }, u.username),
        );
      }),
    );
    const body = el("div", {},
      err,
      nameInput, kindSel && el("div", { class: "mb-2" }, el("label", { class: "form-label small mb-1" }, "类型"), kindSel),
      hostInput, portInput, groupInput,
      el("div", { class: "mb-2" }, el("label", { class: "form-label small mb-1" }, "连接器"), connSel),
      el("div", { class: "mb-2" }, el("label", { class: "form-label small mb-1" }, "授权给操作员"), userChecks),
      el("div", { class: "text-secondary small" }, "凭据字段将在 M2 连接器里程碑加入；真实连接测试当前仅做 TCP 探测。"),
    );
    nameInput.querySelector("input").focus();
    openModal({
      title: isEdit ? `编辑 · ${s.name}` : "添加服务器",
      body,
      okText: "保存",
      onOk: async () => {
        const allowed = [...userChecks.querySelectorAll("input:checked")].map((c) => Number(c.id.split("-")[1]));
        const payload = {
          name: nameInput.querySelector("input").value.trim(),
          host: hostInput.querySelector("input").value.trim(),
          port: Number(portInput.querySelector("input").value || 0),
          kind: kindSel.value,
          group: groupInput.querySelector("input").value.trim(),
          connector: connSel.value,
          allowed_user_ids: allowed,
        };
        if (!payload.name) { err.textContent = "名称必填"; err.classList.remove("d-none"); return false; }
        if (payload.kind === "mock") payload.connector = "mock";
        if (isEdit) await api(`/api/servers/${s.id}`, { method: "PATCH", body: payload });
        else await api("/api/servers", { method: "POST", body: payload });
        this.refresh();
      },
    });
  }
}
