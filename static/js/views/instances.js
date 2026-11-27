// AWS EC2 console-style instance browser (admin) with a LunaConn remote-desktop entry.
// Visual/layout inspiration only: instance specs and zones stay vendor-neutral
// free-form values (editable text) so the same UI fits any provider or on-prem.

import { api, el, escapeHtml, fmtTime, showToast } from "../common.js";
import { openModal, modalErrorBox } from "../ui.js";
import { createPicker } from "../components/picker.js";
import { openVaultModal } from "./vault.js";
import { openLunaConnModal } from "./lunaconn.js";
import { openSshTerminal } from "./ssh.js";
import { openFileBrowser } from "./files.js";

// Vendor-neutral resource specs and zones. These are suggestions only — the
// fields are free-form text, so any provider's naming still works.
const SPEC_PRESETS = [
  "1 vCPU / 1 GB",
  "2 vCPU / 4 GB",
  "4 vCPU / 8 GB",
  "8 vCPU / 16 GB",
  "16 vCPU / 32 GB",
];
const ZONE_PRESETS = ["默认", "可用区 A", "可用区 B", "机房 1", "机房 2", "本地 / 内网"];
const DEFAULT_SPEC = "2 vCPU / 4 GB";
const KINDS = ["linux", "windows", "mock"];
const DEFAULT_PORT = 3389;
const DEFAULT_RDP_WIDTH = 1280;
const DEFAULT_RDP_HEIGHT = 800;
function textInput(value = "", attrs = {}) {
  return el("input", { class: "form-control form-control-sm", value, ...attrs });
}

function selectInput(options, value, attrs = {}) {
  const normalized = options.map((o) => (typeof o === "string" ? { value: o, label: o } : o));
  const select = el("select", { class: "form-select form-select-sm", ...attrs },
    ...normalized.map((o) => el("option", { value: o.value }, o.label)));
  if (value && !normalized.some((o) => o.value === value)) {
    select.append(el("option", { value }, value));
  }
  select.value = value || (normalized[0] ? normalized[0].value : "");
  return select;
}

function formField(label, control, colClass = "col-12 col-md-6") {
  return el("div", { class: colClass },
    el("label", { class: "form-label small mb-1" }, label),
    control,
  );
}

let presetSeq = 0;
function presetInput(presets, value = "", placeholder = "") {
  const id = `ld-preset-${++presetSeq}`;
  const input = textInput(value, { placeholder });
  input.setAttribute("list", id);
  const datalist = el("datalist", { id });
  presets.forEach((preset) => datalist.append(el("option", { value: preset })));
  return { el: el("div", {}, input, datalist), input };
}

function kindBadgeClass(kind) {
  return { linux: "text-bg-info", windows: "text-bg-primary", mock: "text-bg-warning" }[kind] || "text-bg-secondary";
}

export class InstancesView {
  constructor(root) {
    this.root = root;
    this.servers = [];
    this.users = [];
    this.selected = new Set();
    this.search = "";
    this.running = false;
    this.timer = null;
    this.lastUpdated = null;
    this.built = false;
    this.refs = {};
  }

  start() {
    if (this.running) return;
    this.running = true;
    this.refresh();
    this.timer = setInterval(() => this.refresh({ silent: true }), 15000);
  }

  stop() {
    this.running = false;
    if (this.timer) {
      clearInterval(this.timer);
      this.timer = null;
    }
  }

  async refresh(opts = {}) {
    try {
      const [servers, users] = await Promise.all([
        api("/api/servers"),
        api("/api/users").catch(() => []),
      ]);
      this.servers = Array.isArray(servers) ? servers : [];
      this.users = Array.isArray(users) ? users : [];
      this.lastUpdated = new Date();
      const alive = new Set(this.servers.map((s) => s.id));
      this.selected = new Set([...this.selected].filter((id) => alive.has(id)));
      this.render();
    } catch (err) {
      if (err.status === 401) {
        location.reload();
        return;
      }
      if (opts.silent && this.built) return;
      this.built = false;
      this.root.innerHTML = `<div class="alert alert-danger">加载失败：${escapeHtml(err.message)}</div>`;
    }
  }

  /* ------------------------------- rendering ------------------------------- */

  render() {
    if (!this.built) this.buildSkeleton();
    this.renderTable();
    this.renderCards();
    this.updateSummary();
  }

  buildSkeleton() {
    this.root.innerHTML = "";
    this.root.classList.add("instances-view");

    /* toolbar */
    this.refs.title = el("h4", { class: "mb-0 fw-semibold instances-title" }, "实例 (0)");
    this.refs.updated = el("span", { class: "small text-secondary instances-updated" }, "上次更新 —");
    const refreshBtn = el("button", {
      class: "btn btn-sm btn-outline-secondary",
      type: "button",
      title: "刷新实例列表",
      onclick: () => this.refresh(),
    }, el("i", { class: "bi bi-arrow-clockwise" }));

    this.refs.connectBtn = el("button", {
      class: "btn btn-sm btn-primary",
      type: "button",
      title: "请选择 1 台实例",
      onclick: () => this.connect(),
    }, el("i", { class: "bi bi-display me-1" }), "远程桌面");
    this.refs.connectBtn.disabled = true;

    const powerMenu = el("ul", { class: "dropdown-menu" },
      ...[
        ["启动实例", "bi-play-fill"],
        ["停止实例", "bi-stop-circle"],
        ["重启实例", "bi-arrow-repeat"],
      ].map(([label, icon]) => el("li", {},
        el("button", {
          class: "dropdown-item",
          type: "button",
          onclick: () => this.powerAction(label),
        }, el("i", { class: `bi ${icon} me-2` }), label),
      )),
    );
    const powerDropdown = el("div", { class: "dropdown" },
      el("button", {
        class: "btn btn-sm btn-outline-secondary dropdown-toggle",
        type: "button",
        "data-bs-toggle": "dropdown",
        "aria-expanded": "false",
      }, "实例状态"),
      powerMenu,
    );

    this.refs.editOp = el("button", {
      class: "dropdown-item",
      type: "button",
      onclick: () => {
        const targets = this.selectedServers();
        if (targets.length === 1) this.editModal(targets[0]);
      },
    }, el("i", { class: "bi bi-pencil me-2" }), "编辑配置");
    this.refs.testOp = el("button", {
      class: "dropdown-item",
      type: "button",
      onclick: () => {
        const targets = this.selectedServers();
        if (targets.length === 1) this.test(targets[0]);
      },
    }, el("i", { class: "bi bi-plug me-2" }), "测试连接");
    this.refs.editOp.disabled = true;
    this.refs.testOp.disabled = true;

    const operationsDropdown = el("div", { class: "dropdown" },
      el("button", {
        class: "btn btn-sm btn-outline-secondary dropdown-toggle",
        type: "button",
        "data-bs-toggle": "dropdown",
        "aria-expanded": "false",
      }, "操作"),
      el("ul", { class: "dropdown-menu" }, el("li", {}, this.refs.editOp), el("li", {}, this.refs.testOp)),
    );

    const createBtn = el("button", {
      class: "btn btn-sm btn-primary",
      type: "button",
      onclick: () => this.createModal(),
    }, el("i", { class: "bi bi-plus-lg me-1" }), "启动新实例");

    const toolbar = el("div", { class: "instances-toolbar d-flex flex-wrap align-items-center justify-content-between gap-2 mb-2" },
      el("div", { class: "d-flex align-items-baseline flex-wrap gap-3" }, this.refs.title, this.refs.updated),
      el("div", { class: "d-flex flex-wrap align-items-center gap-2" },
        refreshBtn, this.refs.connectBtn, powerDropdown, operationsDropdown, createBtn),
    );

    /* filter bar */
    const filterSets = el("select", {
      class: "form-select form-select-sm filter-sets",
      title: "保存的筛选条件集",
    }, el("option", { value: "" }, "保存的筛选条件集"));

    this.refs.search = textInput("");
    this.refs.search.className = "form-control form-control-sm instances-search";
    this.refs.search.placeholder = "按属性或标签（区分大小写）筛选实例";
    this.refs.search.value = this.search;
    this.refs.search.addEventListener("input", () => {
      this.search = this.refs.search.value;
      this.renderTable();
      this.updateSummary();
    });

    this.refs.filterCount = el("span", { class: "small text-secondary ms-auto instances-filter-count" }, "0 个实例");

    const filterBar = el("div", { class: "instances-filter d-flex flex-wrap align-items-center gap-2 mb-2" },
      filterSets, this.refs.search, this.refs.filterCount);

    /* table */
    this.refs.selectAll = el("input", { type: "checkbox", class: "form-check-input", "aria-label": "全选实例" });
    this.refs.selectAll.addEventListener("change", () => this.toggleSelectAll());
    this.refs.tbody = el("tbody", {});

    const table = el("table", { class: "table table-hover align-middle instances-table mb-0" },
      el("thead", {},
        el("tr", {},
          el("th", { class: "col-check" }, this.refs.selectAll),
          ...["名称", "实例 ID", "实例状态", "规格", "可用区", "公有 IPv4/IPv6", "状态检查", "操作"]
            .map((h) => el("th", {}, h)),
        ),
      ),
      this.refs.tbody,
    );

    const tableCard = el("div", { class: "card instances-table-card shadow-sm" },
      el("div", { class: "table-responsive" }, table));

    this.root.append(toolbar, filterBar, tableCard, this.buildInfoCards());
    this.built = true;
  }

  buildInfoCards() {
    this.refs.alertCount = el("span", { class: "fw-semibold" }, "0 个实例警报");
    this.refs.alertHint = el("div", { class: "small text-secondary mt-1" }, "所有实例均未触发警报");

    const alertsCard = el("div", { class: "col-12 col-lg-4" },
      el("div", { class: "card h-100 instance-info-card" },
        el("div", { class: "card-header py-2" }, "实例警报状态"),
        el("div", { class: "card-body py-2 d-flex flex-column gap-1" },
          el("div", { class: "d-flex align-items-center gap-2" },
            el("i", { class: "bi bi-exclamation-triangle-fill info-icon-warning" }),
            this.refs.alertCount),
          this.refs.alertHint,
        ),
      ),
    );

    const healthCard = el("div", { class: "col-12 col-lg-4" },
      el("div", { class: "card h-100 instance-info-card" },
        el("div", { class: "card-header py-2" }, "服务运行状况"),
        el("div", { class: "card-body py-2 d-flex flex-column gap-1" },
          el("div", { class: "d-flex align-items-center gap-2" },
            el("span", { class: "health-dot" }),
            el("span", { class: "fw-semibold" }, "服务状态"),
            el("span", { class: "health-ok" }, "正常运行"),
          ),
          el("div", { class: "small text-secondary" }, "所有区域服务运行正常"),
        ),
      ),
    );

    const eventsCard = el("div", { class: "col-12 col-lg-4" },
      el("div", { class: "card h-100 instance-info-card" },
        el("div", { class: "card-header py-2" }, "影响实例的运行状况事件"),
        el("div", { class: "card-body py-2 d-flex flex-column gap-1 small" },
          el("div", {}, "打开事件：无"),
          el("div", {}, "即将发生的事件：无"),
        ),
      ),
    );

    return el("div", { class: "row g-3 mt-1 instance-info-cards" }, alertsCard, healthCard, eventsCard);
  }

  filteredServers() {
    const query = this.search;
    if (!query) return this.servers;
    return this.servers.filter((s) => {
      const haystack = [s.name, s.instance_id, s.public_ip, s.group, s.instance_type, s.zone]
        .filter(Boolean)
        .join("\n");
      return haystack.includes(query);
    });
  }

  renderTable() {
    if (!this.refs.tbody) return;
    const rows = this.filteredServers();
    this.refs.tbody.innerHTML = "";
    if (!rows.length) {
      this.refs.tbody.append(el("tr", {},
        el("td", { colspan: "9", class: "text-center text-secondary py-4" },
          this.servers.length ? "没有匹配的实例" : "暂无实例，点击右上角「启动新实例」创建。"),
      ));
    } else {
      rows.forEach((s) => this.refs.tbody.append(this.row(s)));
    }
    if (this.refs.selectAll) {
      const visibleSelected = rows.filter((s) => this.selected.has(s.id)).length;
      const allSelected = rows.length > 0 && visibleSelected === rows.length;
      this.refs.selectAll.checked = allSelected;
      this.refs.selectAll.indeterminate = visibleSelected > 0 && !allSelected;
      this.refs.selectAll.disabled = rows.length === 0;
    }
    this.updateActions();
  }

  renderCards() {
    if (!this.refs.alertCount) return;
    const offline = this.servers.filter((s) => !s.online).length;
    this.refs.alertCount.textContent = `${offline} 个实例警报`;
    this.refs.alertHint.textContent = offline
      ? `${offline} 台实例离线，请检查连接状态`
      : "所有实例均未触发警报";
    this.refs.alertHint.className = `small mt-1 ${offline ? "text-warning" : "text-secondary"}`;
  }

  updateSummary() {
    if (this.refs.title) this.refs.title.textContent = `实例 (${this.servers.length})`;
    if (this.refs.updated) {
      this.refs.updated.textContent = this.lastUpdated
        ? `上次更新 ${fmtTime(this.lastUpdated)}`
        : "上次更新 —";
    }
    if (this.refs.filterCount) {
      this.refs.filterCount.textContent = `${this.filteredServers().length} 个实例`;
    }
  }

  updateActions() {
    const count = this.selected.size;
    const one = count === 1;
    if (this.refs.connectBtn) {
      this.refs.connectBtn.disabled = !one;
      this.refs.connectBtn.title = one ? "打开所选实例的远程桌面" : "请选择 1 台实例";
    }
    if (this.refs.editOp) this.refs.editOp.disabled = !one;
    if (this.refs.testOp) this.refs.testOp.disabled = !one;
  }

  row(s) {
    const online = !!s.online;
    const instanceId = s.instance_id || "—";

    const checkbox = el("input", { type: "checkbox", class: "form-check-input", "aria-label": `选择实例 ${s.name}` });
    checkbox.checked = this.selected.has(s.id);
    checkbox.addEventListener("click", (e) => e.stopPropagation());
    checkbox.addEventListener("change", () => this.toggleSelect(s.id));

    const tags = [
      s.group ? el("span", { class: "badge instance-tag text-bg-secondary" }, s.group) : null,
      s.kind ? el("span", { class: `badge instance-tag ${kindBadgeClass(s.kind)}` }, s.kind) : null,
    ].filter(Boolean);

    const nameCell = el("td", {},
      el("div", { class: "d-flex align-items-center flex-wrap gap-1" },
        el("strong", { class: "instance-name" }, s.name),
        ...tags),
    );

    const idCell = el("td", {}, el("span", { class: "mono small", title: instanceId }, instanceId));

    const stateCell = el("td", {},
      el("span", {
        class: "state-label",
        title: online ? "实例运行中，系统状态检查已通过" : "实例已停止或离线",
      },
        el("span", { class: `status-dot ${online ? "on" : "off"} me-2` }),
        el("span", { class: online ? "state-running" : "state-stopped" }, online ? "正在运行" : "已停止"),
      ),
    );

    const typeCell = el("td", {}, el("span", { class: "mono small" }, s.instance_type || "—"));
    const zoneCell = el("td", {}, el("span", { class: "small" }, s.zone || "—"));

    const addressCell = el("td", {},
      el("div", { class: "mono small" }, s.public_ip || s.host || "—"),
      el("div", { class: "mono small text-secondary" }, "IPv6 —"),
    );

    const checkCell = el("td", {},
      el("span", { class: `small ${online ? "text-success" : "text-secondary"}` }, online ? "已通过" : "正在初始化"),
    );

    const actionCell = el("td", { class: "text-nowrap" },
      el("div", { class: "btn-group btn-group-sm" },
        el("button", {
          class: "btn btn-outline-secondary",
          type: "button",
          title: "打开远程桌面",
          onclick: () => this.openRemoteDesktop(s),
        }, el("i", { class: "bi bi-display" })),
        el("button", {
          class: "btn btn-outline-secondary",
          type: "button",
          title: "SSH 终端",
          onclick: () => openSshTerminal(s),
        }, el("i", { class: "bi bi-terminal" })),
        el("button", {
          class: "btn btn-outline-secondary",
          type: "button",
          title: "文件管理",
          onclick: () => openFileBrowser(s),
        }, el("i", { class: "bi bi-folder2-open" })),
        el("button", {
          class: "btn btn-outline-primary",
          type: "button",
          title: "编辑配置",
          onclick: () => this.editModal(s),
        }, el("i", { class: "bi bi-pencil" })),
        el("button", {
          class: "btn btn-outline-danger",
          type: "button",
          title: "删除实例",
          onclick: () => this.del(s),
        }, el("i", { class: "bi bi-trash" })),
      ),
    );

    const tr = el("tr", { class: this.selected.has(s.id) ? "selected" : "", dataset: { serverId: String(s.id) } },
      el("td", { class: "col-check" }, checkbox),
      nameCell, idCell, stateCell, typeCell, zoneCell, addressCell, checkCell, actionCell,
    );
    tr.addEventListener("click", (e) => {
      if (e.target.closest("button, a, input, select, textarea, label")) return;
      this.toggleSelect(s.id);
    });
    return tr;
  }

  /* ------------------------------- selection ------------------------------- */

  toggleSelect(id) {
    if (this.selected.has(id)) this.selected.delete(id);
    else this.selected.add(id);
    this.renderTable();
  }

  toggleSelectAll() {
    const shouldSelect = this.refs.selectAll.checked;
    this.filteredServers().forEach((s) => {
      if (shouldSelect) this.selected.add(s.id);
      else this.selected.delete(s.id);
    });
    this.renderTable();
  }

  selectedServers() {
    return this.servers.filter((s) => this.selected.has(s.id));
  }

  isMock(s) {
    return s.kind === "mock";
  }

  /* -------------------------------- actions -------------------------------- */

  connect() {
    const targets = this.selectedServers();
    if (targets.length !== 1) {
      showToast("请选择 1 台实例后再打开远程桌面", "warning");
      return;
    }
    this.openRemoteDesktop(targets[0]);
  }

  openRemoteDesktop(server) {
    openLunaConnModal(server, { onVaultLocked: () => this.promptVaultUnlock() });
  }
  async promptVaultUnlock() {
    return openVaultModal(async (master) => {
      await api("/api/vault/unlock", { method: "POST", body: { master_password: master } });
      const badge = document.getElementById("vault-badge");
      if (badge) badge.classList.add("d-none");
      showToast("凭据库已解锁，请在远程桌面中点击「重连」重新建立会话", "success");
    });
  }

  powerAction(label) {
    const targets = this.selectedServers();
    if (!targets.length) {
      showToast("请先选择实例", "warning");
      return;
    }
    const real = targets.filter((s) => !this.isMock(s));
    if (real.length) {
      showToast(`「${label}」为演示操作：${real.length} 台非模拟实例的电源操作将在后续里程碑接入`, "warning");
      return;
    }
    showToast(`（演示）已对 ${targets.length} 台模拟实例执行「${label}」`, "success");
  }

  async test(s) {
    const box = modalErrorBox();
    const status = el("div", { class: "small" }, "测试中…");
    openModal({
      title: `测试连接 · ${s.name}`,
      body: el("div", {}, status, box),
      okText: "关闭",
      onOk: () => true,
    });
    try {
      const result = await api(`/api/servers/${s.id}/test`, { method: "POST", body: {} });
      status.className = result.ok ? "small text-success" : "small text-danger";
      status.textContent = result.detail || (result.ok ? "OK" : "失败");
    } catch (err) {
      status.textContent = "";
      box.textContent = err.message;
      box.classList.remove("d-none");
    }
  }

  async del(s) {
    const confirmed = await openModal({
      title: "删除实例",
      body: el("div", {},
        el("p", { class: "mb-0" },
          `确定删除实例「${escapeHtml(s.name)}」${s.instance_id ? `（${escapeHtml(s.instance_id)}）` : ""}？此操作不可撤销。`)),
      okText: "删除",
      danger: true,
    });
    if (!confirmed) return;
    try {
      await api(`/api/servers/${s.id}`, { method: "DELETE" });
      this.selected.delete(s.id);
      showToast("实例已删除", "success");
      this.refresh();
    } catch (err) {
      showToast(`删除失败：${err.message}`, "danger");
    }
  }

  /* ------------------------------ create / edit ----------------------------- */

  createModal() {
    return this.instanceModal(null);
  }

  editModal(s) {
    return this.instanceModal(s);
  }

  instanceModal(s) {
    const isEdit = !!s;
    const err = modalErrorBox();

    const nameInput = textInput(s?.name || "", { placeholder: "例如 win-01" });
    const kindSel = selectInput(KINDS, s?.kind || "windows", {
      title: "windows（真实 RDP）/ linux（xrdp）/ mock（内置演示桌面）",
    });
    const hostInput = textInput(s?.host || "", { placeholder: "10.0.0.12 或 win-01.example.com" });
    const portInput = textInput(String(s?.port ?? DEFAULT_PORT), { type: "number", min: "1", max: "65535" });
    const sshPortInput = textInput(String(s?.ssh_port ?? 22), { type: "number", min: "1", max: "65535" });
    const publicIpInput = textInput(s?.public_ip || "", { placeholder: "203.0.113.10" });
    const groupInput = textInput(s?.group || "", { placeholder: "例如 production" });
    const specField = presetInput(SPEC_PRESETS, s?.instance_type || DEFAULT_SPEC, "如 2 vCPU / 4 GB");
    const zoneField = presetInput(ZONE_PRESETS, s?.zone || ZONE_PRESETS[0], "如 可用区 A / 机房 1");

    const rdpUserInput = textInput(s?.rdp_username || "Administrator", {
      placeholder: "Administrator",
      autocomplete: "username",
    });
    const rdpDomainInput = textInput(s?.rdp_domain || "", { placeholder: "本地账号留空" });
    const passwordInput = textInput("", {
      type: "password",
      autocomplete: "new-password",
      placeholder: isEdit && s?.has_password ? "已保存，留空则不修改" : "RDP 登录密码",
    });
    const widthInput = textInput(String(s?.rdp_width ?? DEFAULT_RDP_WIDTH), {
      type: "number",
      min: "640",
      max: "1920",
      step: "4",
    });
    const heightInput = textInput(String(s?.rdp_height ?? DEFAULT_RDP_HEIGHT), {
      type: "number",
      min: "480",
      max: "1200",
      step: "4",
    });
    const ignoreCertInput = el("input", { type: "checkbox", class: "form-check-input" });
    ignoreCertInput.checked = s?.rdp_ignore_cert !== false;
    const credentialFields = el("div", { class: "row g-2" },
      formField("RDP 用户名", rdpUserInput, "col-12 col-md-4"),
      formField("域（可选）", rdpDomainInput, "col-12 col-md-4"),
      formField("密码", passwordInput, "col-12 col-md-4"),
    );
    const resolutionFields = el("div", { class: "row g-2" },
      formField("桌面宽度", widthInput, "col-6 col-md-3"),
      formField("桌面高度", heightInput, "col-6 col-md-3"),
    );
    const certField = formField("RDP 证书",
      el("div", { class: "form-check mt-1" },
        el("label", { class: "form-check-label small" },
          ignoreCertInput, " 接受自签名证书（忽略证书校验）")),
      "col-12");

    const syncKind = () => {
      const demo = kindSel.value === "mock";
      credentialFields.classList.toggle("d-none", demo);
      certField.classList.toggle("d-none", demo);
      hostInput.disabled = demo;
      portInput.disabled = demo;
      sshPortInput.disabled = demo;
      if (demo) {
        hostInput.placeholder = "演示实例无需主机地址";
      } else {
        hostInput.placeholder = "10.0.0.12 或 win-01.example.com";
      }
    };
    kindSel.addEventListener("change", syncKind);
    syncKind();

    // Operators allowed to operate this instance - searchable multi-select picker.
    const operators = this.users.filter((u) => u.role === "operator");
    const userPicker = createPicker({
      items: operators.map((u) => ({ value: u.id, label: u.username, sublabel: "操作员" })),
      value: s?.allowed_user_ids || [],
      multiple: true,
      placeholder: operators.length ? "搜索并选择操作员…" : "暂无可授权的操作员",
      searchPlaceholder: "搜索用户名…",
      emptyText: "暂无可授权的操作员",
    });

    const body = el("div", {},
      err,
      el("div", { class: "row g-2" },
        formField("名称 *", nameInput, "col-12 col-md-6"),
        formField("类型", kindSel, "col-6 col-md-3"),
        formField("主机/IP", hostInput, "col-12 col-md-5"),
        formField("RDP 端口", portInput, "col-4 col-md-2"),
        formField("SSH 端口", sshPortInput, "col-4 col-md-2"),
        formField("规格", specField.el, "col-6 col-md-3"),
        formField("可用区", zoneField.el, "col-6 col-md-3"),
        formField("公有 IPv4", publicIpInput, "col-6 col-md-3"),
        formField("分组 / 标签", groupInput, "col-6 col-md-3"),
      ),
      el("hr", { class: "my-2" }),
      credentialFields,
      resolutionFields,
      certField,
      el("div", { class: "row g-2" },
        el("div", { class: "col-12" },
          el("label", { class: "form-label small mb-1" }, "授权给操作员"),
          userPicker.el),
      ),
      el("div", { class: "form-text mt-2" },
        "远程会话统一由面板内置的 LunaConn 建立：真实实例直连目标 3389，演示实例（类型 mock）使用内置桌面。密码只在凭据库解锁时加密保存，编辑时留空表示沿用已保存的密码。"),
    );

    nameInput.focus();

    return openModal({
      title: isEdit ? `编辑实例 · ${escapeHtml(s.name)}` : "启动新实例",
      body,
      okText: isEdit ? "保存" : "启动实例",
      size: "modal-lg",
      onOk: async () => {
        const name = nameInput.value.trim();
        const host = hostInput.value.trim();
        const publicIp = publicIpInput.value.trim();
        const kind = kindSel.value;
        const isDemo = kind === "mock";
        const port = Number(portInput.value) || DEFAULT_PORT;
        const width = Number(widthInput.value) || DEFAULT_RDP_WIDTH;
        const height = Number(heightInput.value) || DEFAULT_RDP_HEIGHT;
        const password = isDemo ? "" : passwordInput.value;

        if (!name) throw new Error("实例名称必填");
        if (!isDemo && !host && !publicIp) {
          throw new Error("真实实例需要填写主机/IP 地址（LunaConn 直连目标）");
        }
        if (!isDemo && (port < 1 || port > 65535)) {
          throw new Error("RDP 端口需在 1–65535 之间");
        }
        if (width < 640 || width > 1920 || width % 4 !== 0) {
          throw new Error("桌面宽度需为 640–1920 且是 4 的倍数");
        }
        if (height < 480 || height > 1200 || height % 4 !== 0) {
          throw new Error("桌面高度需为 480–1200 且是 4 的倍数");
        }
        if (!isDemo && !isEdit && !password) {
          throw new Error("真实 RDP 实例需要填写登录密码");
        }

        const payload = {
          name,
          host: isDemo ? "" : (host || publicIp),
          port,
          ssh_port: Number(sshPortInput.value) || 22,
          kind,
          group: groupInput.value.trim(),
          instance_type: specField.input.value.trim() || DEFAULT_SPEC,
          zone: zoneField.input.value.trim(),
          public_ip: publicIp,
          rdp_username: rdpUserInput.value.trim() || "Administrator",
          rdp_domain: rdpDomainInput.value.trim(),
          rdp_width: width,
          rdp_height: height,
          rdp_ignore_cert: ignoreCertInput.checked,
          allowed_user_ids: userPicker.getValue(),
        };
        if (password) payload.password = password;

        if (isEdit) {
          await api(`/api/servers/${s.id}`, { method: "PATCH", body: payload });
        } else {
          await api("/api/servers", { method: "POST", body: payload });
        }
        showToast(isEdit ? "实例配置已保存" : `实例「${name}」已启动`, "success");
        this.refresh();
      },
    });
  }
}
