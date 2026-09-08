// Overview dashboard: live cards with sparkline charts (ECharts).

import { api, el, escapeHtml, fmtBytesPerSec, fmtTime, KIND_BADGE } from "../common.js";

const METRIC_KEYS = ["cpu", "mem", "disk"];
const NET_KEYS = ["net_rx", "net_tx"];

export class DashboardView {
  constructor(root, ctx) {
    this.root = root;
    this.ctx = ctx;
    this.timer = null;
    this.charts = new Map(); // serverId -> {chart, node}
    this.serverCount = 0;
    this.running = false;
  }

  start() {
    if (this.running) return;
    this.running = true;
    this.refresh();
    this.timer = setInterval(() => this.refresh(), 2000);
  }

  stop() {
    this.running = false;
    if (this.timer) { clearInterval(this.timer); this.timer = null; }
  }

  async refresh() {
    try {
      const data = await api("/api/dashboard?series=1");
      this.render(data);
    } catch (err) {
      if (err.status === 401) { location.reload(); return; }
      this.root.innerHTML = `<div class="alert alert-danger">加载失败：${escapeHtml(err.message)}</div>`;
    }
  }

  render(data) {
    const prevServers = new Set(this.charts.keys());
    data.servers.forEach((s) => prevServers.delete(s.id));
    prevServers.forEach((id) => {
      const chart = this.charts.get(id);
      if (chart) { chart.chart.dispose(); this.charts.delete(id); }
    });

    if (this.serverCount !== data.servers.length) {
      this.serverCount = data.servers.length;
      this.root.innerHTML = "";
      const grid = el("div", { class: "row g-3" });
      data.servers.forEach((s) => grid.append(this.buildCard(s, data.metric_meta)));
      this.root.append(grid);
      // init charts after DOM attach, then fill values immediately
      data.servers.forEach((s) => this.initChart(s));
      data.servers.forEach((s) => this.updateCard(s));
    } else {
      // live update text/bars of existing cards
      data.servers.forEach((s) => this.updateCard(s));
    }
  }

  buildCard(s) {
    const kindBadge = KIND_BADGE[s.kind] || "text-bg-secondary";
    const info = s.sysinfo || {};
    const card = el("div", { class: "col-12 col-sm-6 col-xl-4 col-xxl-3" },
      el("div", { class: "card server-card h-100 shadow-sm", dataset: { serverId: s.id } },
        el("div", { class: "card-header py-2" },
          el("div", { class: "d-flex align-items-center gap-2" },
            el("span", { class: "status-dot on" }),
            el("strong", { class: "h6 mb-0" }, s.name),
            el("span", { class: `badge ${kindBadge}` }, s.kind),
            s.group ? el("span", { class: "badge text-bg-light" }, s.group) : null,
          ),
          el("div", { class: "small text-secondary" }, s.host || "—"),
        ),
        el("div", { class: "card-body py-2" },
          el("div", { class: "d-flex justify-content-between small text-secondary mb-1" },
            el("span", {}, info.os ? String(info.os).split(" ")[0] : "…"),
            el("span", { class: "online-text" }, "…"),
          ),
          ...METRIC_KEYS.map((k) => this.barRow(k, 0)),
          el("div", { class: "mini-chart mt-1" }),
          el("div", { class: "d-flex justify-content-between small text-secondary mt-1" },
            el("span", { class: "metric-chip" }, "↓ -"),
            el("span", { class: "metric-chip" }, "↑ -"),
          ),
        ),
      ),
    );
    return card;
  }

  barRow(key, pct) {
    const colors = { cpu: "#4e79a7", mem: "#f28e2b", disk: "#59a14f" };
    return el("div", { class: "bar-wrap my-1" },
      el("span", { class: "bar-label text-uppercase" }, key),
      el("div", { class: "progress" },
        el("div", {
          class: "progress-bar",
          role: "progressbar",
          style: `width:${pct}%;background:${colors[key]}`,
          dataset: { metric: key },
        }),
      ),
      el("span", { class: "small metric-chip", style: "width:42px;text-align:right", dataset: { metricVal: key } }, "—"),
    );
  }

  initChart(s) {
    const card = this.root.querySelector(`.server-card[data-server-id="${s.id}"]`);
    if (!card) return;
    const node = card.querySelector(".mini-chart");
    const chart = echarts.init(node, document.documentElement.dataset.bsTheme === "dark" ? "dark" : undefined);
    chart.setOption({
      grid: { left: 2, right: 2, top: 4, bottom: 2 },
      xAxis: { type: "time", show: false },
      yAxis: { type: "value", show: false, min: 0, max: 100 },
      tooltip: { trigger: "axis", valueFormatter: (v) => (v == null ? "-" : v.toFixed(1) + "%") },
      series: [
        { name: "CPU", type: "line", showSymbol: false, smooth: true, lineStyle: { width: 1.2 }, itemStyle: { color: "#4e79a7" }, areaStyle: { opacity: 0.12 }, data: [] },
        { name: "内存", type: "line", showSymbol: false, smooth: true, lineStyle: { width: 1.2 }, itemStyle: { color: "#f28e2b" }, areaStyle: { opacity: 0.1 }, data: [] },
      ],
    });
    this.charts.set(s.id, { chart, node });
  }

  updateCard(s) {
    const card = this.root.querySelector(`.server-card[data-server-id="${s.id}"]`);
    if (!card) return;
    const latest = s.latest || {};
    const dot = card.querySelector(".status-dot");
    dot.classList.toggle("on", !!s.online);
    dot.classList.toggle("off", !s.online);
    card.querySelector(".online-text").textContent = s.online ? "在线" : "离线";
    METRIC_KEYS.forEach((k) => {
      const v = latest[k];
      const bar = card.querySelector(`.progress-bar[data-metric="${k}"]`);
      const label = card.querySelector(`[data-metric-val="${k}"]`);
      if (v != null) {
        bar.style.width = Math.min(100, v) + "%";
        label.textContent = v.toFixed(1) + "%";
      }
    });
    const chips = card.querySelectorAll(".metric-chip");
    const rx = latest.net_rx, tx = latest.net_tx;
    chips[0].textContent = "↓ " + fmtBytesPerSec(rx);
    chips[1].textContent = "↑ " + fmtBytesPerSec(tx);

    const entry = this.charts.get(s.id);
    if (entry && s.spark) {
      const cpu = (s.spark.cpu || []).map((p) => [p.ts * 1000, p.v]);
      const mem = (s.spark.mem || []).map((p) => [p.ts * 1000, p.v]);
      entry.chart.setOption({
        series: [{ data: cpu }, { data: mem }],
      });
    }
  }
}
