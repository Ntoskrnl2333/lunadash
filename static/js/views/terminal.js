// xterm.js terminal modal (SSH / mock shell over WebSocket).
//
// Server protocol (see app/api/terminal.py):
//   client -> server: {"type":"data","data":"..."} / {"type":"resize","cols":N,"rows":M}
//   server -> client: plain text terminal output, or JSON control frames
//                     {"type":"ready"|"error"|"exit", ...}
//
// xterm.js and the fit addon are loaded as UMD globals by index.html:
//   window.Terminal                     (vendor/xterm/xterm.js)
//   window.FitAddon.FitAddon            (vendor/xterm/addon-fit.js exposes a namespace)

const TERM_THEME = {
  background: "#0b0e14",
  foreground: "#d6dbe5",
  cursor: "#7aa2f7",
  cursorAccent: "#0b0e14",
  selectionBackground: "rgba(122, 162, 247, 0.35)",
  black: "#1b1f27",
  red: "#f7768e",
  green: "#9ece6a",
  yellow: "#e0af68",
  blue: "#7aa2f7",
  magenta: "#bb9af7",
  cyan: "#7dcfff",
  white: "#c0caf5",
  brightBlack: "#414868",
  brightRed: "#ff7a93",
  brightGreen: "#b9f27c",
  brightYellow: "#ff9e64",
  brightBlue: "#7da6ff",
  brightMagenta: "#c7a9ff",
  brightCyan: "#0db9d7",
  brightWhite: "#e6ebf5",
};

const CONTROL_TYPES = new Set(["ready", "error", "exit"]);

function controlFrame(raw) {
  if (typeof raw !== "string") return null;
  const text = raw.trim();
  if (text.length < 8 || text[0] !== "{" || text[text.length - 1] !== "}") return null;
  let parsed;
  try {
    parsed = JSON.parse(text);
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
  return CONTROL_TYPES.has(parsed.type) ? parsed : null;
}

function wsUrlFor(server) {
  const proto = window.location.protocol === "https:" ? "wss" : "ws";
  return `${proto}://${window.location.host}/ws/servers/${encodeURIComponent(server.id)}/terminal`;
}

/**
 * Open a full-screen xterm.js terminal for one server.
 *
 * @param {object} server  server row from GET /api/servers
 * @param {{onVaultLocked?: () => void}} opts
 */
export function openTerminalModal(server, opts = {}) {
  const root = document.getElementById("modal-root");
  if (!root || !server) return null;

  const TerminalCtor = window.Terminal;
  const fitNamespace = window.FitAddon;
  const FitCtor = fitNamespace && (fitNamespace.FitAddon || fitNamespace);
  if (typeof TerminalCtor !== "function") {
    console.error("[terminal] window.Terminal is not available (xterm.js not loaded)");
    return null;
  }

  const wrap = document.createElement("div");
  wrap.className = "modal fade terminal-modal";
  wrap.tabIndex = -1;
  wrap.setAttribute("aria-hidden", "true");
  wrap.innerHTML = `
    <div class="modal-dialog modal-fullscreen">
      <div class="modal-content">
        <div class="modal-header terminal-header py-2">
          <div class="d-flex align-items-center gap-2 terminal-title-wrap">
            <span class="status-dot pending" data-term-dot></span>
            <strong class="text-truncate" data-term-title>实例</strong>
            <span class="badge text-bg-secondary font-monospace" data-term-id></span>
          </div>
          <div class="d-flex align-items-center gap-2">
            <span class="small terminal-status" data-term-status>准备连接…</span>
            <button type="button" class="btn btn-sm btn-outline-light" data-term-connect>
              <i class="bi bi-arrow-repeat me-1"></i><span data-term-connect-label>连接</span>
            </button>
            <button type="button" class="btn-close btn-close-white" data-bs-dismiss="modal" aria-label="关闭"></button>
          </div>
        </div>
        <div class="modal-body terminal-body p-0">
          <div class="terminal-host" data-term-host></div>
        </div>
        <div class="modal-footer terminal-footer py-1 small" data-term-footer></div>
      </div>
    </div>`;
  root.append(wrap);

  const dotEl = wrap.querySelector("[data-term-dot]");
  const titleEl = wrap.querySelector("[data-term-title]");
  const idEl = wrap.querySelector("[data-term-id]");
  const statusEl = wrap.querySelector("[data-term-status]");
  const connectBtn = wrap.querySelector("[data-term-connect]");
  const connectLabel = wrap.querySelector("[data-term-connect-label]");
  const hostEl = wrap.querySelector("[data-term-host]");
  const footerEl = wrap.querySelector("[data-term-footer]");

  titleEl.textContent = server.name || "实例";
  idEl.textContent = server.instance_id || `#${server.id}`;
  footerEl.innerHTML = `<span><i class="bi bi-terminal me-1"></i>${escapeText(
    `${server.connector || server.kind || "ssh"} · ${server.host || server.public_ip || "—"}:${server.port ?? "—"}`,
  )} · 点击终端获取焦点，关闭此窗口会结束会话</span>`;

  const state = {
    term: null,
    fit: null,
    ws: null,
    disposed: false,
    pending: [],
    url: wsUrlFor(server),
    exitReceived: false,
  };

  function escapeText(value) {
    return String(value).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function setStatus(text, kind) {
    if (!statusEl) return;
    statusEl.textContent = text;
    if (dotEl) dotEl.className = `status-dot ${kind || ""}`.trim();
  }

  function fitTerminal() {
    if (!state.fit) return;
    try {
      state.fit.fit();
    } catch {
      /* geometry is not ready yet (modal still animating) */
    }
  }

  function writeData(raw) {
    if (!state.term || state.disposed) return;
    if (typeof raw === "string") {
      state.term.write(raw);
      return;
    }
    if (raw instanceof ArrayBuffer) {
      state.term.write(new Uint8Array(raw));
      return;
    }
    if (typeof Blob !== "undefined" && raw instanceof Blob) {
      raw.text().then((text) => {
        if (state.term && !state.disposed) state.term.write(text);
      }).catch(() => {});
      return;
    }
    state.term.write(String(raw));
  }

  function sendResize() {
    const ws = state.ws;
    if (!state.term || !ws || ws.readyState !== WebSocket.OPEN) return;
    try {
      ws.send(JSON.stringify({ type: "resize", cols: state.term.cols, rows: state.term.rows }));
    } catch { /* socket closing */ }
  }

  function flushPending() {
    const ws = state.ws;
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    while (state.pending.length) {
      const chunk = state.pending.shift();
      try {
        ws.send(JSON.stringify({ type: "data", data: chunk }));
      } catch {
        break;
      }
    }
  }

  function onData(data) {
    const ws = state.ws;
    if (ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify({ type: "data", data }));
      } catch { /* socket closing */ }
    } else {
      state.pending.push(data);
    }
  }

  function handleControl(frame) {
    if (!state.term) return;
    if (frame.type === "ready") {
      state.exitReceived = false;
      setStatus(`已连接${frame.mode ? `（${frame.mode}）` : ""}`, "on");
      fitTerminal();
      sendResize();
      state.term.focus();
    } else if (frame.type === "error") {
      setStatus("发生错误", "off");
      state.term.writeln(`\r\n\x1b[31m${frame.message || "远端返回错误"}\x1b[0m`);
    } else if (frame.type === "exit") {
      state.exitReceived = true;
      setStatus("会话已结束", "off");
      const code = frame.code != null ? `，退出码 ${frame.code}` : "";
      state.term.writeln(`\r\n\x1b[33m[会话已结束${code}]\x1b[0m`);
    }
  }

  function handleClose(ev) {
    if (!state.term) return;
    const code = ev && typeof ev.code === "number" ? ev.code : 0;
    const reason = ev && typeof ev.reason === "string" ? ev.reason : "";
    connectBtn.disabled = false;
    connectLabel.textContent = "重连";

    if (code === 4401) {
      setStatus("登录失效", "off");
      state.term.writeln("\r\n\x1b[31m[登录失效] 登录状态已过期，请重新登录后再打开终端。\x1b[0m");
      return;
    }
    if (code === 4403) {
      setStatus("无权访问该实例", "off");
      state.term.writeln("\r\n\x1b[31m[无权访问] 当前账号未被授权访问该实例的终端。\x1b[0m");
      return;
    }
    if (code === 4404) {
      setStatus("实例不存在", "off");
      state.term.writeln("\r\n\x1b[31m[实例不存在] 该实例可能已被删除，请刷新实例列表。\x1b[0m");
      return;
    }
    if (code === 4423) {
      setStatus("凭据库未解锁", "off");
      state.term.writeln(
        "\r\n\x1b[33m[凭据库未解锁] 该实例的凭据已加密保存，请先点击右上角「已锁定」徽标输入主密码解锁，然后点击「重连」。\x1b[0m",
      );
      if (typeof opts.onVaultLocked === "function") {
        try {
          opts.onVaultLocked();
        } catch (err) {
          console.error("[terminal] onVaultLocked failed", err);
        }
      }
      return;
    }
    if (state.exitReceived) {
      setStatus("会话已结束", "off");
      return;
    }
    const detail = code ? `（代码 ${code}${reason ? `，${reason}` : ""}）` : "";
    setStatus("连接已断开", "off");
    state.term.writeln(`\r\n\x1b[90m[连接已断开]${detail} 点击「重连」重新建立会话。\x1b[0m`);
  }

  function closeSocket() {
    const ws = state.ws;
    state.ws = null;
    if (!ws) return;
    ws.onopen = null;
    ws.onmessage = null;
    ws.onerror = null;
    ws.onclose = null;
    try {
      ws.close();
    } catch { /* already closed */ }
  }

  function connect() {
    if (state.disposed || !state.term) return;
    closeSocket();
    state.pending = [];
    setStatus("正在连接…", "pending");
    connectBtn.disabled = true;
    connectLabel.textContent = "连接中";
    let ws;
    try {
      ws = new WebSocket(state.url);
    } catch (err) {
      setStatus("无法建立连接", "off");
      state.term.writeln(`\r\n\x1b[31m[无法建立连接] ${err && err.message ? err.message : err}\x1b[0m`);
      connectBtn.disabled = false;
      connectLabel.textContent = "重连";
      return;
    }
    state.ws = ws;

    ws.onopen = () => {
      if (state.ws !== ws || state.disposed) return;
      connectBtn.disabled = false;
      connectLabel.textContent = "重连";
      setStatus("会话已建立，等待就绪…", "pending");
      fitTerminal();
      sendResize();
      flushPending();
      state.term.focus();
    };
    ws.onmessage = (ev) => {
      if (state.ws !== ws || state.disposed) return;
      const frame = controlFrame(ev.data);
      if (frame) {
        handleControl(frame);
        return;
      }
      writeData(ev.data);
    };
    ws.onerror = () => {
      if (state.ws !== ws || state.disposed) return;
      setStatus("连接出错", "off");
    };
    ws.onclose = (ev) => {
      if (state.ws === ws) state.ws = null;
      if (state.disposed) return;
      handleClose(ev);
    };
  }

  function onWindowResize() {
    fitTerminal();
  }

  function initTerminal() {
    if (state.term || state.disposed) return;
    if (typeof FitCtor !== "function") {
      setStatus("缺少 xterm FitAddon", "off");
      console.error("[terminal] window.FitAddon is not available (static/vendor/xterm/addon-fit.js)");
      return;
    }
    const term = new TerminalCtor({
      cursorBlink: true,
      cursorStyle: "bar",
      fontSize: 13,
      lineHeight: 1.2,
      fontFamily: 'ui-monospace, SFMono-Regular, "Cascadia Mono", Consolas, "Liberation Mono", monospace',
      scrollback: 5000,
      theme: TERM_THEME,
      allowProposedApi: true,
    });
    const fit = new FitCtor();
    term.loadAddon(fit);
    term.open(hostEl);
    state.term = term;
    state.fit = fit;
    term.onData(onData);
    term.onResize(() => sendResize());
    window.addEventListener("resize", onWindowResize);
    requestAnimationFrame(() => {
      fitTerminal();
      connect();
    });
  }

  function cleanup() {
    state.disposed = true;
    window.removeEventListener("resize", onWindowResize);
    closeSocket();
    try {
      if (state.fit && typeof state.fit.dispose === "function") state.fit.dispose();
    } catch { /* ignore */ }
    try {
      if (state.term) state.term.dispose();
    } catch { /* ignore */ }
    state.term = null;
    state.fit = null;
    wrap.remove();
  }

  connectBtn.addEventListener("click", () => {
    if (!state.term || state.disposed) return;
    state.exitReceived = false;
    try {
      state.term.reset();
    } catch { /* ignore */ }
    fitTerminal();
    connect();
  });

  const bsModal = new bootstrap.Modal(wrap, { backdrop: "static", keyboard: false });
  wrap.addEventListener("shown.bs.modal", initTerminal, { once: true });
  wrap.addEventListener("hidden.bs.modal", cleanup, { once: true });
  bsModal.show();
  return {
    modal: bsModal,
    close() {
      bsModal.hide();
    },
  };
}
