// Basic interactive SSH terminal over the LCHP ssh WebSocket.

import { el, escapeHtml, showToast } from "../common.js";

const KEY_SEQUENCES = {
  Enter: "\r",
  NumpadEnter: "\r",
  Backspace: "\x7f",
  Tab: "\t",
  Escape: "\x1b",
  ArrowUp: "\x1b[A",
  ArrowDown: "\x1b[B",
  ArrowRight: "\x1b[C",
  ArrowLeft: "\x1b[D",
  Home: "\x1b[H",
  End: "\x1b[F",
  PageUp: "\x1b[5~",
  PageDown: "\x1b[6~",
  Insert: "\x1b[2~",
  Delete: "\x1b[3~",
  F1: "\x1bOP", F2: "\x1bOQ", F3: "\x1bOR", F4: "\x1bOS",
  F5: "\x1b[15~", F6: "\x1b[17~", F7: "\x1b[18~", F8: "\x1b[19~",
  F9: "\x1b[20~", F10: "\x1b[21~", F11: "\x1b[23~", F12: "\x1b[24~",
};

function stripAnsi(text) {
  return text
    .replace(/\x1b\][^\x07]*(?:\x07|\x1b\\)/g, "")
    .replace(/\x1b\[[0-9;?]*[ -/]*[@-~]/g, "")
    .replace(/\x1b[()][A-Za-z0-9]/g, "")
    .replace(/\x1b[@-_]/g, "")
    .replace(/\r/g, "");
}

export function openSshTerminal(server) {
  const root = document.getElementById("modal-root");
  if (!root || !server) return null;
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
            <span class="badge text-bg-secondary font-monospace">${escapeHtml(server.host || "")}:${server.ssh_port || 22}</span>
            <span class="small text-secondary" data-ssh-status>连接中…</span>
          </div>
          <div class="d-flex gap-2">
            <button class="btn btn-sm btn-outline-light" data-ssh-reconnect title="重新连接"><i class="bi bi-arrow-repeat"></i></button>
            <button class="btn btn-sm btn-outline-light" data-ssh-copy title="复制全部输出"><i class="bi bi-clipboard"></i></button>
            <button class="btn-close btn-close-white" data-bs-dismiss="modal" aria-label="关闭"></button>
          </div>
        </div>
        <div class="modal-body p-0 position-relative">
          <pre class="ssh-screen mb-0" data-ssh-screen tabindex="0"></pre>
          <textarea class="ssh-input" data-ssh-input autocomplete="off" autocorrect="off"
                    autocapitalize="off" spellcheck="false" aria-label="SSH 输入"></textarea>
        </div>
        <div class="modal-footer py-1 bg-dark border-secondary">
          <span class="small text-secondary">点击终端区域输入 · Ctrl+C / Ctrl+D 等组合键会发送到远端 · Esc 用于终端</span>
        </div>
      </div>
    </div>`;
  root.append(wrap);
  const modal = new bootstrap.Modal(wrap, { backdrop: "static", keyboard: false });
  const screen = wrap.querySelector("[data-ssh-screen]");
  const input = wrap.querySelector("[data-ssh-input]");
  const statusEl = wrap.querySelector("[data-ssh-status]");
  const dot = wrap.querySelector("[data-ssh-dot]");
  const decoder = new TextDecoder("utf-8");
  let ws = null;
  let output = "";
  let closed = false;
  let pingTimer = null;
  let generation = 0;

  function setStatus(text, kind = "pending") {
    statusEl.textContent = text;
    dot.className = `status-dot ${kind}`;
  }

  function render() {
    const value = stripAnsi(output).slice(-200000);
    screen.textContent = value;
    screen.scrollTop = screen.scrollHeight;
  }

  function fit() {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    const cols = Math.max(40, Math.min(240, Math.floor(screen.clientWidth / 8.2)));
    const rows = Math.max(10, Math.min(80, Math.floor(screen.clientHeight / 18)));
    ws.send(JSON.stringify({ type: "resize", cols, rows }));
  }

  function sendBytes(value) {
    if (!ws || ws.readyState !== WebSocket.OPEN || !value) return;
    ws.send(new TextEncoder().encode(value));
  }

  function connect() {
    if (closed) return;
    generation += 1;
    const current = generation;
    output = "";
    render();
    setStatus("连接中…", "pending");
    if (ws) {
      try { ws.close(); } catch { /* ignore */ }
    }
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(`${proto}://${window.location.host}/ws/servers/${server.id}/ssh`);
    ws.binaryType = "arraybuffer";
    ws.onopen = () => {
      if (current !== generation) return;
      setStatus("已连接，等待 shell…", "pending");
      fit();
      input.focus();
    };
    ws.onmessage = (event) => {
      if (current !== generation) return;
      if (typeof event.data === "string") {
        try {
          const message = JSON.parse(event.data);
          if (message.type === "ready") {
            setStatus("已连接", "on");
            fit();
          } else if (message.type === "error") {
            setStatus("连接失败", "off");
            showToast(message.message || "SSH 连接失败", "danger");
          } else if (message.type === "pong") {
            // latency could be displayed later
          } else if (message.type === "exit") {
            setStatus("会话已结束", "off");
          }
        } catch { /* ignore */ }
        return;
      }
      output += decoder.decode(new Uint8Array(event.data), { stream: true });
      if (output.length > 260000) output = output.slice(-200000);
      render();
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
      if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "ping", t: Date.now() }));
    }, 5000);
  }

  input.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.ctrlKey && event.key.length === 1) {
      event.preventDefault();
      sendBytes(String.fromCharCode(event.key.toUpperCase().charCodeAt(0) - 64));
      return;
    }
    if (event.metaKey) return;
    const sequence = KEY_SEQUENCES[event.code];
    if (sequence) {
      event.preventDefault();
      sendBytes((event.altKey ? "\x1b" : "") + sequence);
      return;
    }
    if (event.key.length === 1) {
      event.preventDefault();
      sendBytes((event.altKey ? "\x1b" : "") + event.key);
    }
  });

  input.addEventListener("compositionend", (event) => {
    sendBytes(event.data || "");
    input.value = "";
  });

  input.addEventListener("paste", (event) => {
    const text = event.clipboardData?.getData("text/plain");
    if (text) {
      event.preventDefault();
      sendBytes(text);
    }
  });

  screen.addEventListener("click", () => input.focus());
  wrap.querySelector("[data-ssh-reconnect]").addEventListener("click", connect);
  wrap.querySelector("[data-ssh-copy]").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(stripAnsi(output));
      showToast("终端输出已复制", "success");
    } catch {
      showToast("复制失败，浏览器不允许访问剪贴板", "warning");
    }
  });
  wrap.addEventListener("shown.bs.modal", () => {
    screen.focus();
    connect();
  }, { once: true });
  wrap.addEventListener("hidden.bs.modal", () => {
    closed = true;
    generation += 1;
    if (pingTimer) clearInterval(pingTimer);
    if (ws) {
      try { ws.close(); } catch { /* ignore */ }
    }
    wrap.remove();
  }, { once: true });
  window.addEventListener("resize", fit);
  modal.show();
  return { modal, element: wrap, reconnect: connect };
}

