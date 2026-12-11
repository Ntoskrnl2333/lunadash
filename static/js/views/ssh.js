// Interactive SSH terminal over the LCHP ssh WebSocket.
// xterm.js handles ANSI colors, CR/LF/backspace, UTF-8 decoding and paste.

import { el, escapeHtml, showToast } from "../common.js";

export function openSshTerminal(server) {
  const root = document.getElementById("modal-root");
  if (!root || !server) return null;
  if (typeof window.Terminal !== "function") {
    showToast("终端组件未加载，请刷新页面", "danger");
    return null;
  }
  const wrap = document.createElement("div");
  wrap.className = "modal fade";
  wrap.tabIndex = -1;
  wrap.innerHTML = `
    <div class="modal-dialog modal-fullscreen">
      <div class="modal-content bg-black">
        <div class="modal-header py-2 bg-dark border-secondary">
          <div class="d-flex align-items-center gap-2">
            <span class="status-dot pending" data-ssh-dot></span>
            <strong class="text-light">${escapeHtml(server.name)} · SSH</strong>
            <span class="badge text-bg-secondary font-monospace">${escapeHtml(server.host || server.peer?.endpoints?.[0] || "LunaConn")}:${server.ssh_port || 22}</span>
            <span class="small text-secondary" data-ssh-status>连接中…</span>
          </div>
          <div class="d-flex gap-2">
            <button class="btn btn-sm btn-outline-light" data-ssh-reconnect title="重新连接"><i class="bi bi-arrow-repeat"></i></button>
            <button class="btn btn-sm btn-outline-light" data-ssh-copy title="复制选中内容"><i class="bi bi-clipboard"></i></button>
            <button class="btn-close btn-close-white" data-bs-dismiss="modal" aria-label="关闭"></button>
          </div>
        </div>
        <div class="modal-body p-0 position-relative">
          <div class="ssh-screen" data-ssh-screen></div>
        </div>
        <div class="modal-footer py-1 bg-dark border-secondary">
          <span class="small text-secondary">支持 ANSI 颜色 / UTF-8 / 方向键 / Ctrl+C · 右键或 Ctrl+Shift+V 粘贴</span>
        </div>
      </div>
    </div>`;
  root.append(wrap);
  const modal = new bootstrap.Modal(wrap, { backdrop: "static", keyboard: false });
  const screen = wrap.querySelector("[data-ssh-screen]");
  const statusEl = wrap.querySelector("[data-ssh-status]");
  const dot = wrap.querySelector("[data-ssh-dot]");
  const encoder = new TextEncoder();
  let ws = null;
  let closed = false;
  let pingTimer = null;
  let generation = 0;
  let term = null;
  let opened = false;
  let resizeObserver = null;

  function setStatus(text, kind = "pending") {
    statusEl.textContent = text;
    dot.className = `status-dot ${kind}`;
  }

  function createTerminal() {
    if (term) return;
    term = new window.Terminal({
      cursorBlink: true,
      cursorStyle: "block",
      fontFamily: '"Cascadia Mono", "Cascadia Code", Consolas, "Microsoft YaHei UI", monospace',
      fontSize: 13,
      lineHeight: 1.15,
      scrollback: 5000,
      convertEol: false,
      allowTransparency: true,
      theme: {
        background: "#05080d",
        foreground: "#d7e2f0",
        cursor: "#8ec5ff",
        selectionBackground: "#264f78",
        black: "#0b0f14", red: "#ff6b6b", green: "#7ee787", yellow: "#e3b341",
        blue: "#79c0ff", magenta: "#d2a8ff", cyan: "#56d4dd", white: "#d7e2f0",
        brightBlack: "#6e7681", brightRed: "#ffa198", brightGreen: "#aff5b4",
        brightYellow: "#f2cc60", brightBlue: "#a5d6ff", brightMagenta: "#e2c5ff",
        brightCyan: "#9ae6ec", brightWhite: "#ffffff",
      },
    });
    term.open(screen);
    term.onData((data) => {
      if (!ws || ws.readyState !== WebSocket.OPEN) return;
      ws.send(encoder.encode(data));
    });
    term.onResize(({ cols, rows }) => {
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "resize", cols, rows }));
      }
    });
    opened = true;
  }

  function fit() {
    if (!term || !opened) return;
    const width = Math.max(320, screen.clientWidth);
    const height = Math.max(200, screen.clientHeight);
    const cols = Math.max(40, Math.min(260, Math.floor((width - 12) / 8.1)));
    const rows = Math.max(10, Math.min(100, Math.floor((height - 8) / 17)));
    term.resize(cols, rows);
  }

  function connect() {
    if (closed) return;
    generation += 1;
    const current = generation;
    setStatus("连接中…", "pending");
    if (ws) {
      try { ws.close(); } catch { /* ignore */ }
    }
    if (term) {
      term.reset();
      term.clear();
    }
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(`${proto}://${window.location.host}/ws/servers/${server.id}/ssh`);
    ws.binaryType = "arraybuffer";
    ws.onopen = () => {
      if (current !== generation) return;
      setStatus("已连接，等待 shell…", "pending");
      fit();
      term?.focus();
    };
    ws.onmessage = (event) => {
      if (current !== generation) return;
      if (typeof event.data === "string") {
        try {
          const message = JSON.parse(event.data);
          if (message.type === "ready") {
            setStatus("已连接", "on");
            fit();
            term?.focus();
          } else if (message.type === "error") {
            setStatus("连接失败", "off");
            showToast(message.message || "SSH 连接失败", "danger");
          } else if (message.type === "exit") {
            setStatus("会话已结束", "off");
          }
        } catch { /* ignore */ }
        return;
      }
      if (term) term.write(new Uint8Array(event.data));
    };
    ws.onerror = () => {
      if (current === generation) setStatus("连接出错", "off");
    };
    ws.onclose = (event) => {
      if (current !== generation) return;
      setStatus(event.code === 1000 ? "会话已结束" : "连接已断开", "off");
    };
    if (pingTimer) clearInterval(pingTimer);
    pingTimer = setInterval(() => {
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "ping", t: Date.now() }));
      }
    }, 5000);
  }

  wrap.querySelector("[data-ssh-reconnect]").addEventListener("click", connect);
  wrap.querySelector("[data-ssh-copy]").addEventListener("click", async () => {
    if (!term) return;
    const selection = term.getSelection();
    if (!selection) {
      showToast("请先在终端里选中文本", "warning");
      return;
    }
    try {
      await navigator.clipboard.writeText(selection);
      term.clearSelection();
      showToast("已复制", "success");
    } catch {
      showToast("复制失败，浏览器不允许访问剪贴板", "warning");
    }
  });
  wrap.addEventListener("shown.bs.modal", () => {
    createTerminal();
    fit();
    term.focus();
    connect();
    resizeObserver = new ResizeObserver(() => fit());
    resizeObserver.observe(screen);
  }, { once: true });
  wrap.addEventListener("hidden.bs.modal", () => {
    closed = true;
    generation += 1;
    if (pingTimer) clearInterval(pingTimer);
    if (ws) {
      try { ws.close(); } catch { /* ignore */ }
    }
    resizeObserver?.disconnect();
    resizeObserver = null;
    term?.dispose();
    term = null;
    wrap.remove();
  }, { once: true });
  modal.show();
  return { modal, element: wrap, reconnect: connect };
}
