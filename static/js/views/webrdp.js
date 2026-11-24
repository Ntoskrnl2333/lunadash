// WebRDP browser viewer: full-screen canvas fed by binary delta frames.
//
// Wire contract lives in docs/webrdp.md. Summary:
//   endpoint      GET /ws/servers/{id}/webrdp (cookie auth, same origin)
//   server->client {type:"status"|"ready"|"stats"|"error"|"exit"|"pong"|"clipboard"} JSON
//                  binary: uint8 version=1, uint8 fmt (1=JPEG, 2=PNG),
//                          uint16 LE x/y/w/h, then encoded image bytes
//   client->server {type:"mouse"|"key"|"text"|"ctrlaltdel"|"refresh"|"quality"|"ping"}
//
// The canvas keeps the RDP session resolution as its backing store; CSS scales
// it to fit the stage, and pointer events are mapped back through the element
// bounding rect so input stays correct at any zoom level.

import { el, fmtBytesPerSec, showToast } from "../common.js";

const FRAME_VERSION = 1;
const FORMAT_JPEG = 1;
const FORMAT_PNG = 2;
const HEADER_SIZE = 10;
const MAX_FRAME_DIMENSION = 4096;
const MAX_CANVAS_PIXELS = 16 * 1024 * 1024;
const MAX_FRAME_PAYLOAD = 32 * 1024 * 1024;
const MAX_QUEUED_FRAMES = 48;
const PING_INTERVAL_MS = 5000;
const DEFAULT_WIDTH = 1280;
const DEFAULT_HEIGHT = 800;
const QUALITY_STORAGE_KEY = "lunadash-rdp-quality";
const QUALITY_OPTIONS = [40, 55, 72, 85];

const MOUSE_BUTTONS = { 0: "left", 1: "middle", 2: "right" };
const PREVENT_KEYS = new Set([
  "Tab", "Enter", "NumpadEnter", "Backspace", "Space", "Delete", "Insert",
  "Home", "End", "PageUp", "PageDown",
  "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Escape",
]);
const SECURITY_LABELS = { nla: "NLA", tls: "TLS", rdp: "RDP", demo: "演示" };

/**
 * Parse one binary desktop frame. Exported so the wire format can be unit
 * tested without a browser; returns `{ok:true, frame}` or `{ok:false, reason}`.
 *
 * @param {ArrayBuffer|Uint8Array|DataView} data
 */
export function parseFrameHeader(data) {
  let bytes;
  if (data instanceof Uint8Array) bytes = data;
  else if (data instanceof ArrayBuffer) bytes = new Uint8Array(data);
  else if (data && ArrayBuffer.isView(data)) {
    bytes = new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
  } else {
    return { ok: false, reason: "type" };
  }

  if (bytes.byteLength < HEADER_SIZE + 1) return { ok: false, reason: "short" };
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const version = view.getUint8(0);
  const fmt = view.getUint8(1);
  const x = view.getUint16(2, true);
  const y = view.getUint16(4, true);
  const width = view.getUint16(6, true);
  const height = view.getUint16(8, true);

  if (version !== FRAME_VERSION) return { ok: false, reason: "version" };
  if (fmt !== FORMAT_JPEG && fmt !== FORMAT_PNG) return { ok: false, reason: "format" };
  if (width === 0 || height === 0) return { ok: false, reason: "size" };
  if (x + width > MAX_FRAME_DIMENSION || y + height > MAX_FRAME_DIMENSION) {
    return { ok: false, reason: "bounds" };
  }
  const payload = bytes.byteLength - HEADER_SIZE;
  if (payload > MAX_FRAME_PAYLOAD) return { ok: false, reason: "payload" };

  return {
    ok: true,
    frame: {
      version,
      fmt,
      x,
      y,
      width,
      height,
      data: bytes.subarray(HEADER_SIZE),
    },
  };
}

function wsUrlFor(server) {
  const proto = window.location.protocol === "https:" ? "wss" : "ws";
  return `${proto}://${window.location.host}/ws/servers/${encodeURIComponent(server.id)}/webrdp`;
}

function storedQuality() {
  const raw = Number(window.localStorage.getItem(QUALITY_STORAGE_KEY));
  return QUALITY_OPTIONS.includes(raw) ? raw : 72;
}

function securityLabel(value) {
  if (!value) return "未知";
  return SECURITY_LABELS[String(value).toLowerCase()] || String(value).toUpperCase();
}

function exitReasonLabel(reason) {
  const map = {
    remote_closed: "远端关闭了会话",
    user_closed: "本地关闭了会话",
    session_closed: "会话已关闭",
  };
  return map[reason] || (reason ? String(reason) : "");
}

/**
 * Open a full-screen WebRDP viewer for one server row.
 *
 * @param {object} server  row from GET /api/servers
 * @param {{onVaultLocked?: () => (void|Promise<void>)}} opts
 * @returns {{modal: object, close: () => void, reconnect: () => void, element: HTMLElement}|null}
 */
export function openWebRDPModal(server, opts = {}) {
  const root = document.getElementById("modal-root");
  if (!root || !server) return null;

  const wrap = document.createElement("div");
  wrap.className = "modal fade rdp-modal";
  wrap.tabIndex = -1;
  wrap.setAttribute("aria-hidden", "true");
  wrap.innerHTML = `
    <div class="modal-dialog modal-fullscreen">
      <div class="modal-content">
        <div class="modal-header rdp-header py-2">
          <div class="d-flex align-items-center gap-2 rdp-title-wrap">
            <span class="status-dot pending" data-rdp-dot></span>
            <strong class="text-truncate" data-rdp-title>远程桌面</strong>
            <span class="badge text-bg-secondary font-monospace" data-rdp-id></span>
            <span class="badge text-bg-primary d-none" data-rdp-mode></span>
          </div>
          <div class="d-flex align-items-center gap-2">
            <span class="small rdp-status" data-rdp-status>准备连接…</span>
            <select class="form-select form-select-sm rdp-quality" data-rdp-quality
                    title="画质（JPEG 质量）" aria-label="画质"></select>
            <button type="button" class="btn btn-sm btn-outline-light" data-rdp-refresh
                    title="请求整屏刷新（修复花屏/丢帧）">
              <i class="bi bi-arrow-clockwise"></i>
            </button>
            <button type="button" class="btn btn-sm btn-outline-light" data-rdp-reconnect
                    title="重新连接远程桌面">
              <i class="bi bi-arrow-repeat me-1"></i><span data-rdp-reconnect-label>重连</span>
            </button>
            <button type="button" class="btn btn-sm btn-outline-light" data-rdp-fullscreen
                    title="全屏（Esc 退出全屏）">
              <i class="bi bi-arrows-fullscreen"></i>
            </button>
            <button type="button" class="btn btn-sm btn-outline-light" data-rdp-cad
                    title="发送 Ctrl+Alt+Del">
              <i class="bi bi-shield-lock me-1"></i><span class="rdp-btn-label">Ctrl+Alt+Del</span>
            </button>
            <button type="button" class="btn btn-sm btn-outline-light" data-rdp-text
                    title="发送文本（支持中文与输入法）">
              <i class="bi bi-keyboard me-1"></i><span class="rdp-btn-label">发送文本</span>
            </button>
            <button type="button" class="btn-close btn-close-white" data-bs-dismiss="modal"
                    aria-label="关闭"></button>
          </div>
        </div>
        <div class="modal-body rdp-body p-0">
          <div class="rdp-stage" data-rdp-stage>
            <canvas class="rdp-canvas" tabindex="0" data-rdp-canvas
                    aria-label="远程桌面画面"></canvas>
            <div class="rdp-overlay d-none" data-rdp-overlay>
              <div class="rdp-overlay-card">
                <div class="spinner-border text-primary d-none" role="status" data-rdp-spinner>
                  <span class="visually-hidden">加载中</span>
                </div>
                <i class="rdp-overlay-icon bi bi-exclamation-octagon d-none" data-rdp-icon></i>
                <h6 class="rdp-overlay-title" data-rdp-overlay-title></h6>
                <p class="rdp-overlay-text" data-rdp-overlay-text></p>
                <div class="rdp-overlay-actions" data-rdp-overlay-actions></div>
              </div>
            </div>
            <div class="rdp-textbar d-none" data-rdp-textbar>
              <div class="d-flex align-items-center justify-content-between mb-1">
                <span class="small rdp-textbar-title">发送文本到远程桌面（Ctrl+Enter 发送）</span>
                <button type="button" class="btn-close btn-close-white btn-sm"
                        aria-label="取消" data-rdp-text-cancel></button>
              </div>
              <textarea class="form-control form-control-sm" rows="2" data-rdp-text-input
                        placeholder="输入要发送的文本，例如中文、路径或命令"></textarea>
              <div class="d-flex justify-content-end gap-2 mt-2">
                <button type="button" class="btn btn-sm btn-secondary" data-rdp-text-cancel>取消</button>
                <button type="button" class="btn btn-sm btn-primary" data-rdp-text-send>发送</button>
              </div>
            </div>
          </div>
        </div>
        <div class="modal-footer rdp-footer py-1 small" data-rdp-footer></div>
      </div>
    </div>`;
  root.append(wrap);

  const byData = (name) => wrap.querySelector(`[data-rdp-${name}]`);
  const dotEl = byData("dot");
  const titleEl = byData("title");
  const idEl = byData("id");
  const modeEl = byData("mode");
  const statusEl = byData("status");
  const qualityEl = byData("quality");
  const refreshBtn = byData("refresh");
  const reconnectBtn = byData("reconnect");
  const reconnectLabel = byData("reconnect-label");
  const fullscreenBtn = byData("fullscreen");
  const cadBtn = byData("cad");
  const textBtn = byData("text");
  const stageEl = byData("stage");
  const canvas = byData("canvas");
  const overlayEl = byData("overlay");
  const spinnerEl = byData("spinner");
  const iconEl = byData("icon");
  const overlayTitleEl = byData("overlay-title");
  const overlayTextEl = byData("overlay-text");
  const overlayActionsEl = byData("overlay-actions");
  const textbarEl = byData("textbar");
  const textInput = byData("text-input");
  const footerEl = byData("footer");

  titleEl.textContent = server.name || "远程桌面";
  idEl.textContent = server.instance_id || `#${server.id}`;

  let modal = null;
  let unsubscribeFullscreen = null;

  const state = {
    ws: null,
    disposed: false,
    generation: 0,
    canvas,
    ctx: null,
    frameQueue: [],
    painting: false,
    awaitingFullFrame: false,
    syncing: false,
    firstFramePainted: false,
    frameCount: 0,
    decodeErrors: 0,
    protocolErrors: 0,
    width: 0,
    height: 0,
    fullRequestTimer: null,
    mode: "",
    security: "",
    stats: null,
    latency: null,
    lastPingAt: 0,
    pingTimer: null,
    pressedKeys: new Set(),
    activeButton: null,
    pendingMove: null,
    moveFrame: 0,
    quality: storedQuality(),
    lastError: "",
    exitReceived: false,
  };

  /* ------------------------------- footer/status ------------------------------ */

  function meta(icon, text, title) {
    return el(
      "span",
      { class: "rdp-meta", title: title || text },
      el("i", { class: `bi ${icon} me-1` }),
      text,
    );
  }

  function renderFooter() {
    if (!footerEl) return;
    footerEl.innerHTML = "";
    const resolution = state.width && state.height
      ? `${state.width}×${state.height}`
      : `${server.rdp_width || DEFAULT_WIDTH}×${server.rdp_height || DEFAULT_HEIGHT}`;
    const mode = state.mode === "demo" ? "演示桌面" : state.mode === "rdp" ? "RDP" : "—";
    const fpsValue = state.stats
      ? Number(state.stats.window_fps ?? state.stats.fps ?? state.stats.avg_fps)
      : NaN;
    const fpsFallback = state.stats ? Number(state.stats.avg_fps) : NaN;
    const fpsNumber = Number.isFinite(fpsValue) && fpsValue > 0
      ? fpsValue
      : (Number.isFinite(fpsFallback) && fpsFallback > 0 ? fpsFallback : NaN);
    const fps = Number.isFinite(fpsNumber) ? `${fpsNumber.toFixed(1)} FPS` : "—";
    const kbpsValue = state.stats
      ? Number(state.stats.window_kbps ?? state.stats.kbps)
      : NaN;
    let bandwidthNumber = Number.isFinite(kbpsValue) && kbpsValue > 0 ? kbpsValue : NaN;
    if (!Number.isFinite(bandwidthNumber) && state.stats) {
      const bytes = Number(state.stats.bytes);
      const elapsed = Number(state.stats.elapsed);
      if (Number.isFinite(bytes) && elapsed > 0) bandwidthNumber = bytes / 1024 / elapsed;
    }
    const bandwidth = Number.isFinite(bandwidthNumber)
      ? fmtBytesPerSec(bandwidthNumber)
      : "—";
    const latency = state.latency != null ? `${state.latency} ms` : "—";
    const address = `${server.host || server.public_ip || "—"}:${server.port ?? 3389}`;

    footerEl.append(
      meta("bi-display", resolution, "远程桌面分辨率"),
      meta("bi-collection-play", mode, "连接模式"),
      meta("bi-shield-check", securityLabel(state.security), "RDP 安全层"),
      meta("bi-speedometer2", fps, "最近一秒帧率"),
      meta("bi-graph-up", bandwidth, "最近一秒画面流量"),
      meta("bi-broadcast-pin", latency, "WebSocket 往返延迟"),
      meta("bi-hdd-network", address, "目标主机"),
      el("span", { class: "rdp-footer-hint ms-auto" }, "点击画面获取键鼠焦点 · 关闭窗口会结束会话"),
    );
  }

  function setStatus(text, kind) {
    if (statusEl) statusEl.textContent = text || "";
    if (dotEl) dotEl.className = `status-dot${kind ? ` ${kind}` : ""}`;
  }

  function setModeBadge() {
    if (!modeEl) return;
    if (!state.mode) {
      modeEl.classList.add("d-none");
      return;
    }
    modeEl.classList.remove("d-none");
    modeEl.textContent = state.mode === "demo" ? "演示桌面" : "RDP";
    modeEl.className = `badge ${state.mode === "demo" ? "text-bg-warning" : "text-bg-primary"}`;
  }

  function setConnectBusy(busy) {
    if (reconnectBtn) reconnectBtn.disabled = busy;
    if (reconnectLabel) reconnectLabel.textContent = busy ? "连接中…" : "重连";
  }

  /* -------------------------------- overlays --------------------------------- */

  function showOverlay({ title, message, icon = "bi-exclamation-octagon", spinner = false, actions = [] }) {
    if (!overlayEl || state.disposed) return;
    overlayEl.classList.remove("d-none");
    if (spinnerEl) spinnerEl.classList.toggle("d-none", !spinner);
    if (iconEl) {
      iconEl.classList.toggle("d-none", spinner || !icon);
      if (icon) iconEl.className = `rdp-overlay-icon bi ${icon}`;
    }
    if (overlayTitleEl) overlayTitleEl.textContent = title || "";
    if (overlayTextEl) overlayTextEl.textContent = message || "";
    if (overlayActionsEl) {
      overlayActionsEl.innerHTML = "";
      actions.forEach((action) => {
        if (!action || !action.label) return;
        overlayActionsEl.append(el("button", {
          type: "button",
          class: `btn btn-sm btn-${action.kind || "secondary"}`,
          onclick: () => {
            try {
              action.onClick?.();
            } catch (err) {
              console.error("[webrdp] 覆盖层操作失败", err);
            }
          },
        }, action.label));
      });
    }
  }

  function hideOverlay() {
    overlayEl?.classList.add("d-none");
  }

  function showLoading(message) {
    showOverlay({ title: "正在连接远程桌面", message: message || "正在建立 WebRDP 会话…", spinner: true });
  }

  function closeAction() {
    return { label: "关闭", kind: "secondary", onClick: () => modal?.hide() };
  }

  function reconnectAction() {
    return { label: "重连", kind: "primary", onClick: () => reconnectNow() };
  }

  function unlockVaultAction(auto = false) {
    const unlock = () => {
      if (typeof opts.onVaultLocked !== "function") return;
      Promise.resolve()
        .then(() => opts.onVaultLocked())
        .then((ok) => {
          if (ok) {
            showToast("凭据库已解锁，正在重连…", "success");
            reconnectNow();
          }
        })
        .catch((err) => console.error("[webrdp] 解锁凭据库失败", err));
    };
    if (auto) unlock();
    return { label: "解锁凭据库", kind: "primary", onClick: unlock };
  }

  /* --------------------------------- canvas ---------------------------------- */

  function setCanvasSize(width, height) {
    const w = Math.round(Number(width) || 0);
    const h = Math.round(Number(height) || 0);
    if (w < 1 || h < 1) return;
    if (w > MAX_FRAME_DIMENSION || h > MAX_FRAME_DIMENSION) return;
    if (w * h > MAX_CANVAS_PIXELS) return;
    if (canvas.width === w && canvas.height === h) return;
    canvas.width = w;
    canvas.height = h;
    // Resizing clears the backing store; repaint an opaque background.
    state.ctx = canvas.getContext("2d", { alpha: false });
    try {
      state.ctx.fillStyle = "#000";
      state.ctx.fillRect(0, 0, w, h);
    } catch { /* canvas unavailable */ }
  }

  function resetCanvas() {
    state.frameQueue.length = 0;
    setCanvasSize(server.rdp_width || DEFAULT_WIDTH, server.rdp_height || DEFAULT_HEIGHT);
    try {
      state.ctx = canvas.getContext("2d", { alpha: false });
      state.ctx.fillStyle = "#000";
      state.ctx.fillRect(0, 0, canvas.width, canvas.height);
    } catch { /* canvas unavailable */ }
  }

  function ensureCanvasForFrame(frame) {
    const isFull = frame.x === 0 && frame.y === 0;
    const targetW = isFull ? frame.width : Math.max(canvas.width, frame.x + frame.width);
    const targetH = isFull ? frame.height : Math.max(canvas.height, frame.y + frame.height);
    if (canvas.width !== targetW || canvas.height !== targetH) setCanvasSize(targetW, targetH);
  }

  function decodeViaImage(blob, rememberUrl) {
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(blob);
      rememberUrl(url);
      const image = new Image();
      image.onload = () => resolve(image);
      image.onerror = () => reject(new Error("image decode failed"));
      image.src = url;
    });
  }

  async function paintFrame(frame, generation) {
    if (state.disposed || generation !== state.generation) return;
    ensureCanvasForFrame(frame);
    const mime = frame.fmt === FORMAT_PNG ? "image/png" : "image/jpeg";
    const blob = new Blob([frame.data], { type: mime });
    let source = null;
    let objectUrl = "";
    try {
      if (typeof createImageBitmap === "function") {
        try {
          source = await createImageBitmap(blob);
        } catch {
          source = await decodeViaImage(blob, (url) => { objectUrl = url; });
        }
      } else {
        source = await decodeViaImage(blob, (url) => { objectUrl = url; });
      }
      if (state.disposed || generation !== state.generation || !source) return;
      const ctx = state.ctx || canvas.getContext("2d", { alpha: false });
      if (!ctx) return;
      ctx.drawImage(source, frame.x, frame.y, frame.width, frame.height);
      state.frameCount += 1;
      if (!state.firstFramePainted) {
        state.firstFramePainted = true;
        hideOverlay();
        setStatus("已连接 · 画面传输中", "on");
      } else if (state.syncing && frame.x === 0 && frame.y === 0) {
        state.syncing = false;
        setStatus("已连接 · 画面传输中", "on");
      }
    } catch (err) {
      state.decodeErrors += 1;
      if (state.decodeErrors === 1) console.warn("[webrdp] 画面帧解码失败", err);
      if (state.decodeErrors === 5) requestFullFrame("画面解码异常，正在请求整屏刷新…");
    } finally {
      if (source && typeof source.close === "function") source.close();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    }
  }

  function pumpFrames() {
    if (state.painting || state.disposed) return;
    state.painting = true;
    const generation = state.generation;
    const step = () => {
      if (state.disposed || generation !== state.generation) {
        state.painting = false;
        return;
      }
      const frame = state.frameQueue.shift();
      if (!frame) {
        state.painting = false;
        return;
      }
      paintFrame(frame, generation).then(step, step);
    };
    step();
  }

  function enqueueFrame(frame, generation) {
    if (state.disposed || generation !== state.generation) return;
    if (state.frameQueue.length >= MAX_QUEUED_FRAMES) {
      // Keep memory bounded; a full-frame refresh restores the desktop.
      state.frameQueue.length = 0;
      state.awaitingFullFrame = true;
      requestFullFrame("画面积压，正在请求整屏刷新…");
      return;
    }
    state.frameQueue.push(frame);
    pumpFrames();
  }

  /* ------------------------------- websocket --------------------------------- */

  function socketOpen() {
    return !!state.ws && state.ws.readyState === WebSocket.OPEN;
  }

  function send(payload) {
    if (!socketOpen()) return false;
    try {
      state.ws.send(JSON.stringify(payload));
      return true;
    } catch {
      return false;
    }
  }

  function stopPing() {
    if (state.pingTimer) {
      clearInterval(state.pingTimer);
      state.pingTimer = null;
    }
  }

  function startPing() {
    stopPing();
    const ping = () => {
      if (!socketOpen()) return;
      state.lastPingAt = Date.now();
      if (send({ type: "ping", t: state.lastPingAt })) {
        // Nothing else to do; pong updates latency.
      }
    };
    ping();
    state.pingTimer = setInterval(ping, PING_INTERVAL_MS);
  }

  function clearFullRequestTimer() {
    if (state.fullRequestTimer) {
      clearTimeout(state.fullRequestTimer);
      state.fullRequestTimer = null;
    }
  }

  function requestFullFrame(message) {
    if (!socketOpen()) return;
    if (message) setStatus(message, "pending");
    if (!send({ type: "refresh" })) return;
    state.awaitingFullFrame = true;
    state.syncing = true;
    state.frameQueue.length = 0;
    clearFullRequestTimer();
    // Safety net: never freeze the viewer if the full frame never arrives.
    state.fullRequestTimer = setTimeout(() => {
      state.fullRequestTimer = null;
      state.awaitingFullFrame = false;
      state.syncing = false;
    }, 8000);
  }

  function resetSessionState() {
    state.awaitingFullFrame = false;
    state.syncing = false;
    state.firstFramePainted = false;
    state.frameCount = 0;
    state.decodeErrors = 0;
    state.protocolErrors = 0;
    clearFullRequestTimer();
    state.width = Number(server.rdp_width) || DEFAULT_WIDTH;
    state.height = Number(server.rdp_height) || DEFAULT_HEIGHT;
    state.mode = "";
    state.security = "";
    state.stats = null;
    state.latency = null;
    state.lastPingAt = 0;
    state.pressedKeys.clear();
    state.activeButton = null;
    state.pendingMove = null;
    state.lastError = "";
    state.exitReceived = false;
    resetCanvas();
    setModeBadge();
    renderFooter();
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
    if (state.disposed) return;
    closeSocket();
    state.generation += 1;
    const generation = state.generation;
    resetSessionState();
    showLoading("正在建立 WebRDP 会话…");
    setStatus("正在连接…", "pending");
    setConnectBusy(true);
    textbarEl.classList.add("d-none");

    let ws;
    try {
      ws = new WebSocket(wsUrlFor(server));
    } catch (err) {
      setConnectBusy(false);
      setStatus("无法建立连接", "off");
      showOverlay({
        title: "无法建立 WebRDP 连接",
        message: err && err.message ? err.message : String(err),
        icon: "bi-plug",
        actions: [reconnectAction(), closeAction()],
      });
      return;
    }
    state.ws = ws;
    ws.binaryType = "arraybuffer";

    ws.onopen = () => {
      if (state.ws !== ws || state.disposed || generation !== state.generation) return;
      setStatus("会话已建立，等待画面…", "pending");
      setConnectBusy(false);
      startPing();
      focusCanvas();
    };

    ws.onmessage = (event) => {
      if (state.ws !== ws || state.disposed || generation !== state.generation) return;
      if (typeof event.data === "string") handleTextFrame(event.data, generation);
      else handleBinaryFrame(event.data, generation);
    };

    ws.onerror = () => {
      if (state.ws !== ws || state.disposed || generation !== state.generation) return;
      setStatus("连接出错", "off");
    };

    ws.onclose = (event) => {
      if (state.ws === ws) state.ws = null;
      if (state.disposed || generation !== state.generation) return;
      stopPing();
      setConnectBusy(false);
      handleClose(event, generation);
    };
  }

  function reconnectNow() {
    if (state.disposed) return;
    connect();
  }

  function onReady(message) {
    state.mode = typeof message.mode === "string" ? message.mode : "";
    state.security = typeof message.security === "string" ? message.security : "";
    const width = Number(message.width);
    const height = Number(message.height);
    if (width > 0 && height > 0) {
      state.width = width;
      state.height = height;
      setCanvasSize(width, height);
    }
    setModeBadge();
    renderFooter();
    setStatus("会话已就绪，等待首帧画面…", "pending");
  }

  function onStats(message) {
    state.stats = message;
    renderFooter();
  }

  function handleBinaryFrame(data, generation) {
    const parsed = parseFrameHeader(data);
    if (!parsed.ok) {
      state.protocolErrors += 1;
      if (state.protocolErrors <= 3) {
        console.warn(`[webrdp] 丢弃异常帧（${parsed.reason}）`);
      }
      return;
    }
    if (state.awaitingFullFrame) {
      const frame = parsed.frame;
      if (!(frame.x === 0 && frame.y === 0)) return;
      state.awaitingFullFrame = false;
      clearFullRequestTimer();
    }
    enqueueFrame(parsed.frame, generation);
  }

  function handleTextFrame(raw, generation) {
    let message;
    try {
      message = JSON.parse(raw);
    } catch {
      return;
    }
    if (!message || typeof message !== "object" || Array.isArray(message)) return;

    switch (message.type) {
      case "status": {
        const text = typeof message.message === "string" ? message.message : "正在连接…";
        setStatus(text, "pending");
        if (message.phase === "connecting" || !state.firstFramePainted) showLoading(text);
        break;
      }
      case "ready":
        onReady(message);
        break;
      case "stats":
        onStats(message);
        break;
      case "error":
        state.lastError = typeof message.message === "string" ? message.message : "";
        setStatus("发生错误", "off");
        showOverlay({
          title: "远程桌面错误",
          message: state.lastError || "远程桌面返回了未知错误。",
          icon: "bi-exclamation-triangle",
          actions: [reconnectAction(), closeAction()],
        });
        break;
      case "exit": {
        state.exitReceived = true;
        const reason = exitReasonLabel(message.reason);
        const code = message.code != null ? `（退出码 ${message.code}）` : "";
        setStatus("会话已结束", "off");
        showOverlay({
          title: "远程桌面会话已结束",
          message: `${reason || "远程桌面会话已结束。"}${code}`,
          icon: "bi-door-closed",
          actions: [reconnectAction(), closeAction()],
        });
        break;
      }
      case "pong": {
        if (typeof message.t === "number") {
          state.latency = Math.max(0, Date.now() - message.t);
          renderFooter();
        }
        break;
      }
      case "clipboard":
        handleClipboard(message.text);
        break;
      default:
        break;
    }
  }

  async function handleClipboard(text) {
    if (typeof text !== "string" || !text) return;
    try {
      await navigator.clipboard.writeText(text);
      showToast("远端剪贴板内容已复制到本地", "success");
    } catch {
      showToast("远端剪贴板内容已就绪，可粘贴到本地输入框", "warning");
    }
  }

  function handleClose(event, generation) {
    if (generation !== state.generation || state.disposed) return;
    if (state.exitReceived) return;
    const code = event && typeof event.code === "number" ? event.code : 1006;
    const reason = event && typeof event.reason === "string" ? event.reason : "";

    if (code === 1000) {
      setStatus("会话已结束", "off");
      showOverlay({
        title: "远程桌面会话已结束",
        message: reason ? `结束原因：${exitReasonLabel(reason)}` : "远程桌面会话已正常结束。",
        icon: "bi-door-closed",
        actions: [reconnectAction(), closeAction()],
      });
      return;
    }
    if (code === 4401) {
      setStatus("登录已过期", "off");
      showOverlay({
        title: "登录已过期",
        message: "登录状态已失效，请重新登录后再打开远程桌面。",
        icon: "bi-person-lock",
        actions: [
          { label: "重新登录", kind: "primary", onClick: () => window.location.reload() },
          closeAction(),
        ],
      });
      return;
    }
    if (code === 4403) {
      setStatus("无权访问该实例", "off");
      showOverlay({
        title: "无权访问该实例",
        message: "当前账号未被授权访问该实例的远程桌面，请联系管理员分配权限。",
        icon: "bi-shield-lock",
        actions: [closeAction()],
      });
      return;
    }
    if (code === 4404) {
      setStatus("实例不存在", "off");
      showOverlay({
        title: "实例不存在",
        message: "该实例可能已被删除，请关闭窗口并刷新实例列表。",
        icon: "bi-question-circle",
        actions: [closeAction()],
      });
      return;
    }
    if (code === 4422) {
      setStatus("连接器不支持", "off");
      showOverlay({
        title: "连接器不支持",
        message: "该实例的连接器不是 WebRDP，请编辑实例并保存为 WebRDP 后重试。",
        icon: "bi-shuffle",
        actions: [closeAction()],
      });
      return;
    }
    if (code === 4423) {
      setStatus("凭据库已锁定", "off");
      const unlock = unlockVaultAction(true);
      showOverlay({
        title: "凭据库已锁定",
        message: "该实例的 RDP 凭据已加密保存。请先输入主密码解锁凭据库，然后重连。",
        icon: "bi-shield-lock",
        actions: [unlock, reconnectAction(), closeAction()],
      });
      return;
    }
    if (code === 4429) {
      setStatus("会话冲突", "off");
      showOverlay({
        title: "该实例已有进行中的会话",
        message: reason || "面板同一时刻只允许一个远程桌面会话，请先结束已有会话再重连。",
        icon: "bi-people",
        actions: [reconnectAction(), closeAction()],
      });
      return;
    }
    if (code === 1011) {
      setStatus("远程桌面连接失败", "off");
      showOverlay({
        title: "远程桌面连接失败",
        message: state.lastError || "服务端 RDP 连接或内部错误，请检查目标主机、凭据与网络后重连。",
        icon: "bi-exclamation-octagon",
        actions: [reconnectAction(), closeAction()],
      });
      return;
    }
    if (code === 4400) {
      setStatus("请求参数错误", "off");
      showOverlay({
        title: "请求参数错误",
        message: "WebRDP 请求格式不正确，请重试或联系管理员。",
        icon: "bi-exclamation-circle",
        actions: [reconnectAction(), closeAction()],
      });
      return;
    }

    const detail = code ? `（代码 ${code}${reason ? `：${reason}` : ""}）` : "";
    setStatus("连接已断开", "off");
    showOverlay({
      title: "WebRDP 连接已断开",
      message: `与面板的远程桌面连接已断开${detail}，可以尝试重连。`,
      icon: "bi-plug",
      actions: [reconnectAction(), closeAction()],
    });
  }

  /* ------------------------------- input: mouse ------------------------------- */

  function canvasPoint(event) {
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return { x: 0, y: 0 };
    const x = Math.round(((event.clientX - rect.left) / rect.width) * canvas.width);
    const y = Math.round(((event.clientY - rect.top) / rect.height) * canvas.height);
    return {
      x: Math.max(0, Math.min(canvas.width - 1, x)),
      y: Math.max(0, Math.min(canvas.height - 1, y)),
    };
  }

  function onMouseMove(event) {
    if (state.disposed || !socketOpen()) return;
    state.pendingMove = { point: canvasPoint(event) };
    if (state.moveFrame) return;
    state.moveFrame = window.requestAnimationFrame(() => {
      state.moveFrame = 0;
      const pending = state.pendingMove;
      state.pendingMove = null;
      if (!pending || state.disposed || !socketOpen()) return;
      send({ type: "mouse", action: "move", x: pending.point.x, y: pending.point.y });
    });
  }

  function onMouseDown(event) {
    if (state.disposed || !socketOpen()) return;
    const button = MOUSE_BUTTONS[event.button];
    if (!button) return;
    event.preventDefault();
    focusCanvas();
    const point = canvasPoint(event);
    state.activeButton = button;
    send({ type: "mouse", action: "down", button, x: point.x, y: point.y });
  }

  function releaseMouse(event) {
    if (state.disposed || !state.activeButton) return;
    const button = state.activeButton;
    state.activeButton = null;
    if (!socketOpen()) return;
    const point = canvasPoint(event);
    send({ type: "mouse", action: "up", button, x: point.x, y: point.y });
  }

  function onWheel(event) {
    if (state.disposed || !socketOpen()) return;
    event.preventDefault();
    const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 100 : 1;
    let delta = Math.round((event.deltaY || 0) * unit);
    if (!delta) return;
    delta = Math.max(-480, Math.min(480, delta));
    const point = canvasPoint(event);
    send({
      type: "mouse",
      action: "wheel",
      button: delta < 0 ? "up" : "down",
      delta,
      x: point.x,
      y: point.y,
    });
  }

  function onContextMenu(event) {
    event.preventDefault();
  }

  /* ------------------------------ input: keyboard ----------------------------- */

  function shouldPreventKey(event) {
    if (event.ctrlKey || event.metaKey) return false;
    if (PREVENT_KEYS.has(event.code)) return true;
    return /^F([1-9]|1[0-2])$/.test(event.code);
  }

  function onKeyDown(event) {
    if (state.disposed || !socketOpen()) return;
    if (event.code === "Escape" && document.fullscreenElement) return;
    if (event.code === "F11") return;
    send({ type: "key", code: event.code, down: true });
    state.pressedKeys.add(event.code);
    if (shouldPreventKey(event)) event.preventDefault();
  }

  function onKeyUp(event) {
    if (state.disposed) return;
    state.pressedKeys.delete(event.code);
    if (!socketOpen()) return;
    send({ type: "key", code: event.code, down: false });
    if (shouldPreventKey(event)) event.preventDefault();
  }

  function releasePressedKeys() {
    if (!socketOpen()) {
      state.pressedKeys.clear();
      return;
    }
    state.pressedKeys.forEach((code) => send({ type: "key", code, down: false }));
    state.pressedKeys.clear();
  }

  function focusCanvas() {
    try {
      canvas.focus({ preventScroll: true });
    } catch {
      canvas.focus();
    }
  }

  /* ------------------------------ text dialog --------------------------------- */

  function showTextDialog() {
    if (state.disposed) return;
    textbarEl.classList.remove("d-none");
    textInput.value = "";
    setTimeout(() => textInput.focus(), 30);
  }

  function hideTextDialog() {
    textbarEl.classList.add("d-none");
    focusCanvas();
  }

  function sendTextFromDialog() {
    const value = textInput.value;
    if (!value) {
      hideTextDialog();
      return;
    }
    if (!send({ type: "text", text: value })) {
      showToast("连接尚未就绪，无法发送文本", "warning");
      return;
    }
    hideTextDialog();
  }

  function onTextInputKeyDown(event) {
    if (event.key === "Escape") {
      event.preventDefault();
      hideTextDialog();
      return;
    }
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      sendTextFromDialog();
    }
  }

  /* ------------------------------- clipboard ---------------------------------- */

  function onPaste(event) {
    if (state.disposed || !socketOpen()) return;
    const target = event.target;
    if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable)) {
      return;
    }
    const text = event.clipboardData?.getData("text/plain") || "";
    if (!text) return;
    event.preventDefault();
    if (send({ type: "text", text })) {
      showToast(`已向远程桌面发送 ${text.length} 个字符`, "success");
    }
  }

  /* -------------------------------- fullscreen -------------------------------- */

  function syncFullscreenUi() {
    if (!fullscreenBtn) return;
    const active = document.fullscreenElement === stageEl || document.fullscreenElement === wrap;
    const icon = fullscreenBtn.querySelector("i");
    if (icon) icon.className = active ? "bi bi-fullscreen-exit" : "bi bi-arrows-fullscreen";
    fullscreenBtn.title = active ? "退出全屏（Esc）" : "全屏（Esc 退出全屏）";
  }

  async function toggleFullscreen() {
    if (state.disposed) return;
    const target = stageEl || wrap;
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen();
      } else if (target.requestFullscreen) {
        await target.requestFullscreen();
      } else if (target.webkitRequestFullscreen) {
        target.webkitRequestFullscreen();
      } else {
        showToast("当前浏览器不支持全屏", "warning");
      }
    } catch (err) {
      console.warn("[webrdp] 切换全屏失败", err);
      showToast("切换全屏失败", "warning");
    }
  }

  /* ---------------------------------- wire up --------------------------------- */

  const qualityFragment = document.createDocumentFragment();
  QUALITY_OPTIONS.forEach((value) => {
    qualityFragment.append(el("option", { value: String(value) }, `${value}%`));
  });
  qualityEl.append(qualityFragment);
  qualityEl.value = String(state.quality);
  qualityEl.addEventListener("change", () => {
    const value = Number(qualityEl.value);
    if (!QUALITY_OPTIONS.includes(value)) return;
    state.quality = value;
    try {
      window.localStorage.setItem(QUALITY_STORAGE_KEY, String(value));
    } catch { /* storage disabled */ }
    send({ type: "quality", jpeg: value });
  });

  refreshBtn.addEventListener("click", () => requestFullFrame("已请求整屏刷新…"));
  reconnectBtn.addEventListener("click", () => reconnectNow());
  fullscreenBtn.addEventListener("click", () => toggleFullscreen());
  cadBtn.addEventListener("click", () => {
    if (!send({ type: "ctrlaltdel" })) showToast("连接尚未就绪", "warning");
  });
  textBtn.addEventListener("click", () => showTextDialog());
  wrap.querySelectorAll("[data-rdp-text-cancel]").forEach((button) => {
    button.addEventListener("click", () => hideTextDialog());
  });
  byData("text-send").addEventListener("click", () => sendTextFromDialog());
  textInput.addEventListener("keydown", onTextInputKeyDown);

  canvas.addEventListener("mousemove", onMouseMove);
  canvas.addEventListener("mousedown", onMouseDown);
  canvas.addEventListener("mouseup", releaseMouse);
  canvas.addEventListener("wheel", onWheel, { passive: false });
  canvas.addEventListener("contextmenu", onContextMenu);
  canvas.addEventListener("keydown", onKeyDown);
  canvas.addEventListener("keyup", onKeyUp);
  canvas.addEventListener("blur", releasePressedKeys);
  canvas.addEventListener("click", () => focusCanvas());

  document.addEventListener("paste", onPaste, true);
  document.addEventListener("fullscreenchange", syncFullscreenUi);
  unsubscribeFullscreen = () => document.removeEventListener("fullscreenchange", syncFullscreenUi);

  const onWindowMouseUp = (event) => releaseMouse(event);
  window.addEventListener("mouseup", onWindowMouseUp);

  /* --------------------------------- lifecycle -------------------------------- */

  function cleanup() {
    if (state.disposed) return;
    state.disposed = true;
    state.generation += 1;
    clearFullRequestTimer();
    stopPing();
    closeSocket();
    releasePressedKeys();
    state.frameQueue.length = 0;
    state.pressedKeys.clear();
    state.activeButton = null;
    if (state.moveFrame) cancelAnimationFrame(state.moveFrame);
    window.removeEventListener("mouseup", onWindowMouseUp);
    document.removeEventListener("paste", onPaste, true);
    try { unsubscribeFullscreen?.(); } catch { /* noop */ }
    if (document.fullscreenElement && typeof document.exitFullscreen === "function") {
      document.exitFullscreen().catch(() => {});
    }
    try {
      canvas.width = 1;
      canvas.height = 1;
      state.ctx = null;
    } catch { /* canvas already gone */ }
    wrap.remove();
  }

  const modalInstance = new bootstrap.Modal(wrap, { backdrop: "static", keyboard: false });
  modal = modalInstance;
  wrap.addEventListener("shown.bs.modal", () => {
    if (state.disposed) return;
    focusCanvas();
    connect();
  }, { once: true });
  wrap.addEventListener("hidden.bs.modal", cleanup, { once: true });
  modalInstance.show();

  renderFooter();
  return {
    modal: modalInstance,
    close() {
      modalInstance.hide();
    },
    reconnect() {
      reconnectNow();
    },
    element: wrap,
  };
}
