// LunaConn peer/network view: LCHP node status, peer configuration and retry state.

import { api, el, escapeHtml, showToast } from "../common.js";
import { openModal, modalErrorBox } from "../ui.js";

const STATE_LABELS = {
  connected: "已连接",
  dialing: "拨号中",
  idle: "等待重试",
  waiting: "仅入站",
  disconnected: "已断开",
  error: "错误",
  disabled: "已停用",
};

const SERVICE_LABELS = {
  control: "控制",
  status: "状态",
  ssh: "SSH",
  rdp: "RDP",
  file: "文件",
};

function stateBadge(state) {
  const kind = state === "connected" ? "on" : state === "dialing" ? "pending" : "off";
  return el("span", { class: "d-inline-flex align-items-center gap-1" },
    el("span", { class: `status-dot ${kind}` }),
    el("span", { class: "small" }, STATE_LABELS[state] || state || "—"));
}

function field(label, control, col = "col-12 col-md-6") {
  return el("div", { class: col },
    el("label", { class: "form-label small mb-1" }, label), control);
}

function checkboxGroup(options, selected) {
  const wrap = el("div", { class: "d-flex flex-wrap gap-3" });
  const boxes = [];
  options.forEach(([value, label]) => {
    const input = el("input", { type: "checkbox", class: "form-check-input" });
    input.checked = selected.includes(value);
    boxes.push({ value, input });
    wrap.append(el("label", { class: "form-check form-check-inline small mb-0" },
      input, el("span", { class: "ms-1" }, label)));
  });
  return { el: wrap, values: () => boxes.filter((b) => b.input.checked).map((b) => b.value) };
}

function splitList(value) {
  return String(value || "").split(/[\n,，\s]+/).map((v) => v.trim()).filter(Boolean);
}

export class PeersView {
  constructor(root) {
    this.root = root;
    this.status = null;
    this.peers = [];
    this.servers = [];
    this.running = false;
    this.built = false;
    this.timer = null;
    this.refs = {};
  }

  start() {
    if (this.running) return;
    this.running = true;
    this.refresh();
    this.timer = setInterval(() => this.refresh({ silent: true }), 5000);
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
      const [status, peers, servers] = await Promise.all([
        api("/api/lunaconn/status"),
        api("/api/lunaconn/peers"),
        api("/api/servers").catch(() => []),
      ]);
      this.status = status || {};
      this.peers = Array.isArray(peers) ? peers : [];
      this.servers = Array.isArray(servers) ? servers.filter((s) => s.kind !== "mock") : [];
      this.render();
    } catch (err) {
      if (err.status === 401) { location.reload(); return; }
      if (opts.silent && this.built) return;
      this.built = false;
      this.root.innerHTML = `<div class="alert alert-danger">加载 LunaConn 网络失败：${escapeHtml(err.message)}</div>`;
    }
  }

  render() {
    if (!this.built) this.build();
    this.renderHeader();
    this.renderPeers();
  }

  build() {
    this.root.innerHTML = "";
    this.refs.title = el("h4", { class: "mb-0 fw-semibold" }, "LunaConn 网络");
    this.refs.subtitle = el("div", { class: "small text-secondary" }, "");
    this.refs.refresh = el("button", {
      class: "btn btn-sm btn-outline-secondary", type: "button",
      onclick: () => this.refresh(),
    }, el("i", { class: "bi bi-arrow-clockwise" }));
    this.refs.add = el("button", {
      class: "btn btn-sm btn-primary", type: "button",
      onclick: () => this.edit(null),
    }, el("i", { class: "bi bi-plus-lg me-1" }), "添加 LunaConn 节点");
    this.refs.cards = el("div", { class: "row g-2 mb-3" });
    this.refs.tbody = el("tbody", {});
    const table = el("table", { class: "table table-hover align-middle mb-0" },
      el("thead", {}, el("tr", {},
        ...["节点", "关联实例", "端点", "传输", "状态", "重试", "最近错误", "操作"].map((h) => el("th", {}, h)))),
      this.refs.tbody);
    const card = el("div", { class: "card shadow-sm" },
      el("div", { class: "table-responsive" }, table));
    this.root.append(
      el("div", { class: "d-flex flex-wrap align-items-center justify-content-between gap-2 mb-3" },
        el("div", {}, this.refs.title, this.refs.subtitle),
        el("div", { class: "d-flex gap-2" }, this.refs.refresh, this.refs.add)),
      this.refs.cards,
      card);
    this.built = true;
  }

  renderHeader() {
    const s = this.status || {};
    this.refs.subtitle.textContent =
      `本机 ${s.node_name || "—"} · ${s.node_id || "—"} · 混合端口 ${s.port || "—"} ` +
      `(TCP ${s.tcp ? "开" : "关"} / UDP ${s.udp ? "开" : "关"})`;
    this.refs.cards.innerHTML = "";
    const cards = [
      ["已连接节点", String(s.connected ?? 0), "bi-plug"],
      ["配置节点", String(this.peers.length), "bi-hdd-network"],
      ["UDP 可用", s.udp ? "是" : "否", "bi-broadcast"],
      ["重试间隔", `${this.peers[0]?.retry_interval ?? 10}s`, "bi-arrow-repeat"],
    ];
    cards.forEach(([label, value, icon]) => {
      this.refs.cards.append(el("div", { class: "col-6 col-lg-3" },
        el("div", { class: "card h-100" },
          el("div", { class: "card-body py-2 d-flex align-items-center gap-2" },
            el("i", { class: `bi ${icon} text-primary fs-4` }),
            el("div", {}, el("div", { class: "small text-secondary" }, label),
              el("div", { class: "fw-semibold" }, value))))));
    });
  }

  serverName(id) {
    const server = this.servers.find((s) => s.id === id);
    return server ? server.name : id ? `#${id}` : "—";
  }

  renderPeers() {
    if (!this.refs.tbody) return;
    this.refs.tbody.innerHTML = "";
    if (!this.peers.length) {
      this.refs.tbody.append(el("tr", {},
        el("td", { colspan: "8", class: "text-center text-secondary py-4" },
          "尚未配置 LunaConn 子机。点击「添加 LunaConn 节点」填写 node_id、端点和 PSK。")));
      return;
    }
    this.peers.forEach((peer) => {
      const transports = (peer.transports || []).join(" / ").toUpperCase() || "—";
      const retry = peer.state === "connected"
        ? (peer.rtt_ms != null ? `RTT ${peer.rtt_ms}ms` : "已连接")
        : `${peer.retry_interval ?? 10}s`;
      const error = peer.last_error || "—";
      const actions = el("div", { class: "btn-group btn-group-sm" },
        el("button", {
          class: "btn btn-outline-primary", type: "button", title: "测试控制流",
          onclick: () => this.test(peer),
        }, el("i", { class: "bi bi-plug" })),
        el("button", {
          class: "btn btn-outline-secondary", type: "button", title: "编辑",
          onclick: () => this.edit(peer),
        }, el("i", { class: "bi bi-pencil" })),
        el("button", {
          class: "btn btn-outline-danger", type: "button", title: "删除",
          onclick: () => this.remove(peer),
        }, el("i", { class: "bi bi-trash" })));
      this.refs.tbody.append(el("tr", {},
        el("td", {},
          el("div", { class: "fw-semibold" }, peer.name || peer.node_id.slice(0, 8)),
          el("div", { class: "mono small text-secondary" }, peer.node_id)),
        el("td", {}, this.serverName(peer.server_id)),
        el("td", { class: "mono small" }, ...(peer.endpoints || []).map((v) => el("div", {}, v))),
        el("td", { class: "small" }, transports),
        el("td", {}, stateBadge(peer.state),
          el("div", { class: "small text-secondary" },
            `${peer.dial === false ? "仅入站" : "双向拨号"}${peer.transport ? ` · ${peer.transport}` : ""}`)),
        el("td", { class: "small" }, retry),
        el("td", { class: "small text-danger text-truncate", style: "max-width:240px", title: error }, error),
        el("td", {}, actions)));
    });
  }

  async test(peer) {
    try {
      const result = await api(`/api/lunaconn/peers/${peer.id}/test`, { method: "POST", body: {} });
      showToast(result.ok ? `控制流正常，往返 ${result.latency_ms ?? "?"}ms` : `测试失败：${result.detail}`,
        result.ok ? "success" : "danger");
    } catch (err) {
      showToast(`测试失败：${err.message}`, "danger");
    }
  }

  async remove(peer) {
    const ok = await openModal({
      title: "删除 LunaConn 节点",
      body: el("p", { class: "mb-0" },
        `确定删除节点「${escapeHtml(peer.name || peer.node_id)}」？该节点关联实例将无法建立 RDP/SSH/文件隧道。`),
      okText: "删除", danger: true,
    });
    if (!ok) return;
    try {
      await api(`/api/lunaconn/peers/${peer.id}`, { method: "DELETE" });
      showToast("节点已删除", "success");
      this.refresh();
    } catch (err) {
      showToast(`删除失败：${err.message}`, "danger");
    }
  }

  edit(peer) {
    const isEdit = !!peer;
    const err = modalErrorBox();
    const nodeInput = el("input", { class: "form-control form-control-sm", value: peer?.node_id || "", placeholder: "UUID，与子机配置 node.id 一致", disabled: isEdit });
    const nameInput = el("input", { class: "form-control form-control-sm", value: peer?.name || "", placeholder: "例如 win10-lab" });
    const endpointInput = el("textarea", { class: "form-control form-control-sm", rows: "2", placeholder: "10.0.0.12:17890" });
    endpointInput.value = (peer?.endpoints || []).join("\n");
    const pskInput = el("input", { class: "form-control form-control-sm", type: "password", placeholder: isEdit ? "留空表示不修改" : "与子机配置的 PSK 一致" });
    const retryInput = el("input", { class: "form-control form-control-sm", type: "number", min: "1", max: "3600", value: peer?.retry_interval ?? 10 });
    const enabledInput = el("input", { type: "checkbox", class: "form-check-input" });
    enabledInput.checked = peer?.enabled !== false;
    const dialInput = el("input", { type: "checkbox", class: "form-check-input" });
    dialInput.checked = peer?.dial !== false;
    const serverSelect = el("select", { class: "form-select form-select-sm" },
      el("option", { value: "" }, "不关联实例"),
      ...this.servers.map((s) => el("option", { value: String(s.id) }, `${s.name} (#${s.id})`)));
    serverSelect.value = peer?.server_id ? String(peer.server_id) : "";
    const transportPicker = checkboxGroup([["udp", "UDP"], ["tcp", "TCP"]], peer?.transports || ["udp", "tcp"]);
    const servicePicker = checkboxGroup(
      Object.entries(SERVICE_LABELS),
      peer?.services || ["control", "status", "ssh", "rdp", "file"]);
    const syncDial = () => {
      endpointInput.placeholder = dialInput.checked
        ? "10.0.0.12:17890"
        : "可留空：由对方主动拨入";
    };
    dialInput.addEventListener("change", syncDial);
    syncDial();
    const body = el("div", {},
      err,
      el("div", { class: "row g-2" },
        field("node_id *", nodeInput, "col-12 col-md-7"),
        field("名称", nameInput, "col-12 col-md-5"),
        field("端点（每行一个，host:port；仅入站可留空）", endpointInput, "col-12"),
        field(isEdit ? "PSK（留空不修改）" : "PSK *", pskInput, "col-12 col-md-6"),
        field("重试间隔（秒）", retryInput, "col-6 col-md-3"),
        field("关联实例", serverSelect, "col-6 col-md-3"),
        field("传输方式", transportPicker.el, "col-12"),
        field("允许服务", servicePicker.el, "col-12"),
        field("", el("div", { class: "form-check mt-1" },
          el("label", { class: "form-check-label small" }, enabledInput, " 启用该节点")), "col-12 col-md-6"),
        field("", el("div", { class: "form-check mt-1" },
          el("label", { class: "form-check-label small" }, dialInput,
            " 本机主动拨号（无公网 IP / 只能被对方访问时取消）")), "col-12 col-md-6")),
      el("div", { class: "form-text mt-2" },
        "PSK 用凭据库加密保存。双方每 retry_interval 秒对未连接节点重试；如果目标机没有公网 IP，取消本机主动拨号并让目标机用 dial: true 拨向本机即可。RDP/SSH/文件均走同一个混合端口。"));
    nodeInput.focus();
    return openModal({
      title: isEdit ? `编辑 LunaConn 节点 · ${escapeHtml(peer.name || peer.node_id)}` : "添加 LunaConn 节点",
      body, okText: isEdit ? "保存" : "添加", size: "modal-lg",
      onOk: async () => {
        const node_id = nodeInput.value.trim();
        const endpoints = splitList(endpointInput.value);
        if (!node_id) throw new Error("node_id 必填");
        if (dialInput.checked && !endpoints.length) throw new Error("主动拨号节点至少填写一个端点");
        if (!isEdit && !pskInput.value) throw new Error("PSK 必填");
        if (!transportPicker.values().length) throw new Error("至少选择一种传输方式");
        if (!servicePicker.values().length) throw new Error("至少选择一个服务");
        const payload = {
          name: nameInput.value.trim(),
          endpoints,
          transports: transportPicker.values(),
          services: servicePicker.values(),
          retry_interval: Number(retryInput.value) || 10,
          enabled: enabledInput.checked,
          dial: dialInput.checked,
          server_id: serverSelect.value ? Number(serverSelect.value) : null,
        };
        if (pskInput.value) payload.psk = pskInput.value;
        if (isEdit) {
          await api(`/api/lunaconn/peers/${peer.id}`, { method: "PATCH", body: payload });
        } else {
          payload.node_id = node_id;
          payload.psk = pskInput.value;
          await api("/api/lunaconn/peers", { method: "POST", body: payload });
        }
        showToast(isEdit ? "LunaConn 节点已保存" : "LunaConn 节点已添加", "success");
        this.refresh();
      },
    });
  }
}
