// File browser over the LCHP file service.

import { api, el, escapeHtml, showToast } from "../common.js";

function joinPath(base, name) {
  if (!base || base === ".") return name;
  return `${base.replace(/\/+$/, "")}/${name}`;
}

function parentPath(path) {
  const clean = String(path || ".").replace(/\\/g, "/").replace(/\/+$/, "");
  if (!clean || clean === ".") return ".";
  const index = clean.lastIndexOf("/");
  return index <= 0 ? "." : clean.slice(0, index);
}

function formatSize(size) {
  const value = Number(size) || 0;
  if (value > 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MB`;
  if (value > 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${value} B`;
}

export function openFileBrowser(server) {
  const root = document.getElementById("modal-root");
  if (!root || !server) return null;
  const wrap = document.createElement("div");
  wrap.className = "modal fade";
  wrap.tabIndex = -1;
  wrap.innerHTML = `
    <div class="modal-dialog modal-xl modal-dialog-scrollable">
      <div class="modal-content">
        <div class="modal-header py-2">
          <h6 class="modal-title"><i class="bi bi-folder2-open me-2"></i>文件管理 · ${escapeHtml(server.name)}</h6>
          <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="关闭"></button>
        </div>
        <div class="modal-body">
          <div class="d-flex flex-wrap align-items-center gap-2 mb-2">
            <button class="btn btn-sm btn-outline-secondary" data-files-up title="上级目录"><i class="bi bi-arrow-up"></i></button>
            <button class="btn btn-sm btn-outline-secondary" data-files-refresh title="刷新"><i class="bi bi-arrow-clockwise"></i></button>
            <span class="small text-secondary mono" data-files-path>.</span>
            <span class="ms-auto d-flex gap-1">
              <button class="btn btn-sm btn-outline-primary" data-files-mkdir><i class="bi bi-folder-plus me-1"></i>新建目录</button>
              <label class="btn btn-sm btn-outline-primary mb-0"><i class="bi bi-upload me-1"></i>上传
                <input type="file" class="d-none" data-files-upload>
              </label>
            </span>
          </div>
          <div class="alert alert-danger py-2 small d-none" data-files-error></div>
          <div class="table-responsive border rounded">
            <table class="table table-sm table-hover mb-0">
              <thead><tr><th>名称</th><th style="width:110px">大小</th><th style="width:170px">修改时间</th><th style="width:110px">操作</th></tr></thead>
              <tbody data-files-body></tbody>
            </table>
          </div>
          <div class="form-text mt-2">文件操作通过 LunaConn 的 LCHP file 流完成，受子机配置的根目录白名单限制。</div>
        </div>
        <div class="modal-footer py-1"><button class="btn btn-sm btn-secondary" data-bs-dismiss="modal">关闭</button></div>
      </div>
    </div>`;
  root.append(wrap);
  const modal = new bootstrap.Modal(wrap);
  const tbody = wrap.querySelector("[data-files-body]");
  const pathEl = wrap.querySelector("[data-files-path]");
  const errorEl = wrap.querySelector("[data-files-error]");
  const upBtn = wrap.querySelector("[data-files-up]");
  const uploadInput = wrap.querySelector("[data-files-upload]");
  let cwd = ".";

  function showError(message) {
    errorEl.textContent = message || "";
    errorEl.classList.toggle("d-none", !message);
  }

  async function load(path = ".") {
    showError("");
    tbody.innerHTML = `<tr><td colspan="4" class="text-center text-secondary py-3">加载中…</td></tr>`;
    try {
      const data = await api(`/api/servers/${server.id}/files?path=${encodeURIComponent(path)}`);
      cwd = path;
      pathEl.textContent = path || ".";
      upBtn.disabled = path === ".";
      tbody.innerHTML = "";
      if (path !== ".") {
        tbody.append(el("tr", {},
          el("td", {}, el("a", { href: "#", class: "small", onclick: (e) => { e.preventDefault(); load(parentPath(path)); } },
            el("i", { class: "bi bi-arrow-return-left me-1" }), "..")),
          el("td", {}, ""), el("td", {}, ""), el("td", {}, "")));
      }
      (data.entries || []).forEach((entry) => {
        const fullPath = joinPath(path, entry.name);
        const nameLink = entry.dir
          ? el("a", { href: "#", onclick: (e) => { e.preventDefault(); load(fullPath); } },
              el("i", { class: "bi bi-folder-fill text-warning me-1" }), entry.name)
          : el("span", {}, el("i", { class: "bi bi-file-earmark me-1" }), entry.name);
        const actions = el("div", { class: "d-flex gap-1" });
        if (!entry.dir) {
          actions.append(el("a", {
            class: "btn btn-sm btn-outline-secondary", title: "下载",
            href: `/api/servers/${server.id}/files/download?path=${encodeURIComponent(fullPath)}`,
          }, el("i", { class: "bi bi-download" })));
        }
        actions.append(el("button", {
          class: "btn btn-sm btn-outline-danger", title: "删除",
          onclick: () => remove(entry, fullPath),
        }, el("i", { class: "bi bi-trash" })));
        tbody.append(el("tr", {},
          el("td", { class: "small" }, nameLink),
          el("td", { class: "small" }, entry.dir ? "—" : formatSize(entry.size)),
          el("td", { class: "small text-secondary" }, entry.mtime ? new Date(entry.mtime * 1000).toLocaleString("zh-CN") : "—"),
          el("td", {}, actions)));
      });
      if (!(data.entries || []).length) {
        tbody.append(el("tr", {}, el("td", { colspan: "4", class: "text-center text-secondary py-3" }, "空目录")));
      }
    } catch (err) {
      tbody.innerHTML = "";
      showError(err.message);
    }
  }

  async function remove(entry, path) {
    if (!window.confirm(`确定删除「${entry.name}」？`)) return;
    try {
      await api(`/api/servers/${server.id}/files`, {
        method: "POST", body: { op: "delete", path },
      });
      showToast("已删除", "success");
      load(cwd);
    } catch (err) {
      showError(err.message);
    }
  }

  async function mkdir() {
    const name = window.prompt("新建目录名称");
    if (!name) return;
    try {
      await api(`/api/servers/${server.id}/files`, {
        method: "POST", body: { op: "mkdir", path: joinPath(cwd, name) },
      });
      load(cwd);
    } catch (err) {
      showError(err.message);
    }
  }

  uploadInput.addEventListener("change", async () => {
    const file = uploadInput.files?.[0];
    if (!file) return;
    if (file.size > 5 * 1024 * 1024) {
      showToast("单个文件请小于 5 MB", "warning");
      uploadInput.value = "";
      return;
    }
    try {
      const data = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
        reader.onerror = () => reject(new Error("读取文件失败"));
        reader.readAsDataURL(file);
      });
      await api(`/api/servers/${server.id}/files`, {
        method: "POST",
        body: { op: "write", path: joinPath(cwd, file.name), data },
      });
      showToast("上传完成", "success");
      load(cwd);
    } catch (err) {
      showError(err.message);
    } finally {
      uploadInput.value = "";
    }
  });

  upBtn.addEventListener("click", () => load(parentPath(cwd)));
  wrap.querySelector("[data-files-refresh]").addEventListener("click", () => load(cwd));
  wrap.querySelector("[data-files-mkdir]").addEventListener("click", mkdir);
  wrap.addEventListener("shown.bs.modal", () => load("."), { once: true });
  wrap.addEventListener("hidden.bs.modal", () => wrap.remove(), { once: true });
  modal.show();
  return { modal, element: wrap };
}

