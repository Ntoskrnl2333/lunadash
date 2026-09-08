// Shared helpers: fetch wrapper + small DOM utils.

export async function api(path, options = {}) {
  const opts = {
    method: options.method || "GET",
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    credentials: "same-origin",
  };
  if (options.body !== undefined) opts.body = JSON.stringify(options.body);
  const res = await fetch(path, opts);
  let data = null;
  const text = await res.text();
  if (text) {
    try { data = JSON.parse(text); } catch { data = text; }
  }
  if (!res.ok) {
    const detail = data && data.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : `HTTP ${res.status}`;
    const err = new Error(detail);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k === "html") node.innerHTML = v;
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else if (k === "dataset") Object.assign(node.dataset, v);
    else node.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c == null) continue;
    node.append(c.nodeType ? c : document.createTextNode(c));
  }
  return node;
}

export function showToast(message, kind = "danger") {
  const root = document.getElementById("modal-root");
  const wrap = el("div", {
    class: `toast align-items-center text-bg-${kind} border-0`,
    role: "alert",
  });
  wrap.innerHTML = `<div class="d-flex"><div class="toast-body">${escapeHtml(String(message))}</div>
    <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button></div>`;
  const container = el("div", {
    class: "toast-container position-fixed top-0 end-0 p-3",
    style: "z-index: 2000",
  }, wrap);
  root.append(container);
  const toast = new bootstrap.Toast(wrap, { delay: 2600 });
  toast.show();
  wrap.addEventListener("hidden.bs.toast", () => container.remove());
}

export function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

export function fmtBytesPerSec(kbps) {
  if (kbps == null) return "-";
  if (kbps >= 1024) return (kbps / 1024).toFixed(2) + " MB/s";
  return kbps.toFixed(0) + " KB/s";
}

export function fmtTime(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  return d.toLocaleTimeString("zh-CN", { hour12: false });
}

export const KIND_BADGE = {
  linux: "text-bg-success",
  windows: "text-bg-info",
  mock: "text-bg-warning",
};
