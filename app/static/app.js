/* 跨主机时钟复盘台前端（原生 JS，无构建依赖） */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  wid: null,
  ws: null,
  history: [],
  pair: {
    wsId: null,            // 当前配对面板对应的工作区 id（用于识别新工作区）
    fwd: new Set(),        // 选中的网关转发日志 id（≤12）
    recv: new Set(),       // 选中的下游接收日志 id（≤12）
    latLow: 0,
    latHigh: 250,
    interfaceFilter: "",   // 接口过滤（空 = 全部接口）
    armed: false,          // 用户已配置过配对（载入样例或手动计算后置真）
    resp: null,            // 最近一次 /api/pairing/solve 响应
    solving: false,
  },
};

const VERDICT_META = {
  strict_b_before_a: {
    cls: "verdict-before", icon: "⏪", title: "B 严格早于 A",
    hist: "h-before", short: "B 早于 A（可判定）",
  },
  strict_b_after_a: {
    cls: "verdict-after", icon: "⏩", title: "B 严格晚于 A",
    hist: "h-after", short: "B 晚于 A（可判定）",
  },
  undetermined: {
    cls: "verdict-undetermined", icon: "❓", title: "范围包含零，无法判定严格先后",
    hist: "h-undet", short: "无法判定严格先后",
  },
  missing_evidence: {
    cls: "verdict-missing", icon: "🧭", title: "探测不连通，提示缺证",
    hist: "h-missing", short: "缺证",
  },
  conflict: {
    cls: "verdict-conflict", icon: "⛔", title: "探测矛盾，无可行偏差",
    hist: "h-conflict", short: "探测矛盾",
  },
  error: { cls: "verdict-conflict", icon: "⚠️", title: "请求出错", hist: "h-conflict", short: "错误" },
};

const HOST_COLORS = ["#2f5fe0", "#15803d", "#b45309", "#4338ca", "#0e7490", "#be185d", "#65a30d", "#9333ea"];
const hostColor = (h) => {
  let hsh = 0;
  for (const ch of String(h)) hsh = (hsh * 31 + ch.charCodeAt(0)) >>> 0;
  return HOST_COLORS[hsh % HOST_COLORS.length];
};

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function fmtMs(ts) {
  if (ts === null || ts === undefined || Number.isNaN(Number(ts))) return "—";
  const d = new Date(Number(ts));
  const p = (n, l = 2) => String(n).padStart(l, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ` +
    `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${p(d.getMilliseconds(), 3)}`;
}

function fmtRange(r) {
  if (!r) return "—";
  return `[${r[0]}, ${r[1]}] ms`;
}

let toastTimer = null;
function toast(message, kind = "") {
  const el = $("#toast") || (() => {
    const d = document.createElement("div");
    d.id = "toast";
    d.className = "toast";
    document.body.appendChild(d);
    return d;
  })();
  el.textContent = message;
  el.className = `toast show ${kind === "error" ? "toast-error" : kind === "ok" ? "toast-ok" : ""}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = "toast"; }, 3600);
}

function flashMessages(container, items, kind = "msg-warn") {
  const box = $(container);
  if (!items || !items.length) { box.innerHTML = ""; return; }
  const rows = items.map((i) => `<div class="msg ${kind}">⚠️ <div>${esc(i.message || JSON.stringify(i))}</div></div>`).join("");
  box.innerHTML = rows;
}

async function api(path, options = {}) {
  const opts = { headers: {}, ...options };
  if (state.wid) opts.headers["X-Workspace-Id"] = state.wid;
  if (opts.body && !(opts.body instanceof FormData)) {
    opts.headers["Content-Type"] = "application/json";
    if (typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
  }
  const resp = await fetch(path, opts);
  let data = null;
  try { data = await resp.json(); } catch (_) { /* non-json */ }
  if (!resp.ok) {
    const err = new Error((data && data.error) || `HTTP ${resp.status}`);
    err.data = data;
    throw err;
  }
  return data;
}

/* ---------------- 区间数轴图 ---------------- */
function rangeChart(lo, hi, status) {
  const W = 660, H = 140, padL = 58, padR = 58, yBar = 62, yAxis = 96;
  const vals = [lo, hi, 0];
  let mn = Math.min(...vals), mx = Math.max(...vals);
  if (mn === mx) { mn -= 1; mx += 1; }
  const spanPad = (mx - mn) * 0.22;
  mn -= spanPad; mx += spanPad;
  const x = (v) => padL + ((v - mn) / (mx - mn)) * (W - padL - padR);
  const color = status === "strict_b_before_a" ? "#4338ca"
    : status === "strict_b_after_a" ? "#15803d" : "#b45309";
  const x0 = x(0), xl = x(lo), xh = x(hi);
  const exact = lo === hi;
  const labelAnchorLo = xl < padL + 70 ? "start" : "middle";
  const labelAnchorHi = xh > W - padR - 70 ? "end" : "middle";

  return `
  <svg class="range-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="真实时间差范围数轴">
    <line class="axis" x1="${padL}" y1="${yAxis}" x2="${W - padR}" y2="${yAxis}"/>
    <line class="zero-line" x1="${x0}" y1="34" x2="${x0}" y2="${yAxis + 10}"/>
    <text x="${x0}" y="28" text-anchor="middle" fill="#dc2626" style="fill:#dc2626;font-weight:700">0（同时）</text>
    <text x="${padL - 8}" y="${yAxis + 4}" text-anchor="end">${Math.round(mn)}</text>
    <text x="${W - padR + 8}" y="${yAxis + 4}" text-anchor="start">${Math.round(mx)}</text>
    <text x="${padL}" y="${yAxis + 24}" text-anchor="start">D = T_B − T_A（毫秒）</text>
    ${exact
      ? `<circle class="endpoint" cx="${xl}" cy="${yBar}" r="7" fill="${color}"/>
         <text x="${xl}" y="${yBar - 16}" text-anchor="middle" style="font-weight:700;fill:${color}">${lo} ms（同一主机精确值）</text>`
      : `<line class="range-bar" x1="${xl}" y1="${yBar}" x2="${xh}" y2="${yBar}" stroke="${color}"/>
         <circle class="endpoint" cx="${xl}" cy="${yBar}" fill="#fff" stroke="${color}" stroke-width="3"/>
         <circle class="endpoint" cx="${xh}" cy="${yBar}" fill="#fff" stroke="${color}" stroke-width="3"/>
         <text x="${xl}" y="${yBar - 16}" text-anchor="${labelAnchorLo}" style="font-weight:700;fill:${color}">${lo}</text>
         <text x="${xh}" y="${yBar - 16}" text-anchor="${labelAnchorHi}" style="font-weight:700;fill:${color}">${hi}</text>`}
  </svg>`;
}

function chainHtml(chains) {
  const renderChain = (steps, title) => {
    if (!steps || !steps.length) return "";
    const nodes = [];
    steps.forEach((s, i) => {
      nodes.push(`<span class="chain-step" title="${esc(s.constraint)}｜权 ${s.weight} ms｜探测 ${esc(s.probe_id)}">
        ${esc(s.from)} → ${esc(s.to)} <span style="opacity:.75">[${esc(s.probe_id)}, ${s.weight >= 0 ? "+" : ""}${s.weight}]</span></span>`);
      if (i < steps.length - 1) nodes.push(`<span class="chain-arrow">→</span>`);
    });
    return `<div class="chain-box"><div class="chain-title">${title}</div>
      <div class="chain-steps">${nodes.join("")}</div></div>`;
  };
  return renderChain(chains.upper, "上界链（沿约束 a→b 的最短路，给出 o_B−o_A 上界）") +
         renderChain(chains.lower, "下界链（反向最短路，给出 o_B−o_A 下界）");
}

function conflictsHtml(conflicts) {
  if (!conflicts || !conflicts.length) return "";
  return conflicts.map((g) => `
    <div class="conflict-panel">
      <h3>⚠️ ${esc(g.summary || "存在相互冲突的探测")}</h3>
      <div class="conflict-probe-list">
        ${(g.probes || []).map((p) => {
          const origin = p.source === "supplement"
            ? `<span class="status-pill status-sup">补交${p.batch_id ? " · " + esc(p.batch_id.slice(0, 14)) : ""}</span>`
            : `<span class="status-pill status-ok">原记录</span>`;
          const resolving = p.is_resolving ? `<span class="status-pill status-bad">移除它可消除负环</span>` : "";
          const reasons = (p.structural_issues || []).map((r) => `<div class="cp-reason">· ${esc(r)}</div>`).join("");
          return `<div class="conflict-probe">
            <div class="cp-head">
              <span class="event-id">${esc(p.probe_id)}</span>
              ${origin}${resolving}
              <span class="host-tag">${esc(p.src)} → ${esc(p.dst)}</span>
              <span class="status-pill ${p.interval && p.interval[0] <= p.interval[1] ? "status-ok" : "status-bad"}">
                偏差区间 [${p.interval?.[0]}, ${p.interval?.[1]}]
              </span>
            </div>
            <div class="cp-meta">四时刻约束区间 L=${p.interval?.[0]}，U=${p.interval?.[1]}（ms）</div>
            ${reasons}
          </div>`;
        }).join("")}
      </div>
      ${g.cycle && g.cycle.length ? `
        <div class="cycle-box">
          <div class="chain-title" style="color:#991b1b">负环上的约束边（权值之和 &lt; 0）：</div>
          <div class="chain-steps">
            ${g.cycle.map((e) => `<span class="cycle-step" title="${esc(e.constraint)}">${esc(e.from)}→${esc(e.to)} w=${e.weight}（${esc(e.probe_id)}）</span>`).join('<span class="chain-arrow" style="color:#b91c1c">→</span>')}
          </div>
        </div>` : ""}
    </div>`).join("");
}

function resultCardHtml(result, opts = {}) {
  const meta = VERDICT_META[result.status] || VERDICT_META.error;
  const a = result.event_a, b = result.event_b;
  const range = result.true_diff_range;
  const chart = range ? rangeChart(range[0], range[1], result.status) : "";
  const metrics = range ? `
    <div class="result-grid">
      <div class="metric"><div class="m-label">本地时刻差 t_B − t_A</div>
        <div class="m-value">${result.raw_local_diff_ms} ms</div></div>
      <div class="metric"><div class="m-label">偏差差 o_${b.host} − o_${a.host}</div>
        <div class="m-value">${fmtRange(result.offset_diff_range)}</div></div>
      <div class="metric"><div class="m-label">真实时间差 D = T_B − T_A</div>
        <div class="m-value" style="color:${meta.cls.includes("after") ? "#15803d" : meta.cls.includes("before") ? "#4338ca" : "#b45309"}">${fmtRange(range)}</div></div>
      <div class="metric"><div class="m-label">推算方式</div>
        <div class="m-value" style="font-size:12px;font-family:inherit">${result.same_host ? "同主机抵消" : "多跳约束最短路"}</div></div>
    </div>` : "";

  return `
  <div class="verdict-card ${meta.cls}">
    <div class="verdict-top">
      <span class="verdict-icon">${meta.icon}</span>
      <span class="verdict-title">${esc(result.verdict_label || meta.title)}</span>
      ${range ? `<span class="verdict-range">D ∈ ${fmtRange(range)}</span>` : ""}
    </div>
    <div class="verdict-sub">
      A = <strong>${esc(a.id)}</strong>（${esc(a.host)}，${fmtMs(a.ts_ms)}）
      B = <strong>${esc(b.id)}</strong>（${esc(b.host)}，${fmtMs(b.ts_ms)}）
    </div>
    ${chart}
    ${metrics}
    ${result.method ? `<div class="method-box">${esc(result.method)}</div>` : ""}
    ${chainHtml(result.bound_chains || { upper: [], lower: [] })}
  </div>`;
}

/* ---------------- 渲染工作区 ---------------- */
function applyWorkspace(data) {
  state.wid = data.wid || state.wid;
  state.ws = data.workspace;
  renderWorkspace();
}

function renderWorkspace() {
  const ws = state.ws;
  const badge = $("#workspaceBadge");
  if (!ws) {
    badge.className = "chip chip-muted";
    badge.textContent = "未载入数据";
    return;
  }
  badge.className = "chip chip-ok";
  badge.innerHTML = `<span class="dot"></span>已载入：${esc(ws.name)}（${ws.events.length} 事件 / ${(ws.logs || []).length} 配对日志 / ${ws.probes.length} 原探测 / ${ws.batches.length} 补交批次）`;

  $("#eventCount").textContent = ws.events.length;
  $("#probeCount").textContent = ws.probes.length;
  renderGraph();
  renderEvents();
  renderProbes();
  populateSelects();
  renderBatches();
  renderHistory();
  renderPairing();

  if (ws.parse_issues && ws.parse_issues.length) {
    flashMessages("#loadMessages", ws.parse_issues, "msg-warn");
  } else {
    $("#loadMessages").innerHTML = "";
  }
}

function renderGraph() {
  const ws = state.ws;
  const g = ws.graph || { hosts: [], components: [] };
  const base = ws.base_graph || g;
  const compColor = (i) => HOST_COLORS[i % HOST_COLORS.length];
  let html = `<div class="graph-meta">有效探测图：${g.probe_count} 条探测，${g.hosts.length} 台主机，` +
    `${g.components.length} 个连通分量${g.feasible ? "，约束一致" : "，<strong style='color:#b91c1c'>存在矛盾</strong>"}；` +
    `原记录图含 ${base.probe_count} 条探测。</div>`;
  g.components.forEach((comp, ci) => {
    html += comp.map((h) => `<span class="host-chip"><span class="comp-dot" style="background:${compColor(ci)}"></span>${esc(h)}</span>`).join("");
  });
  $("#graphOverview").innerHTML = html;
}

function renderEvents() {
  const tbody = $("#eventsTable tbody");
  const selA = $("#selectA").value;
  const selB = $("#selectB").value;
  tbody.innerHTML = state.ws.events.map((e, i) => {
    const rowCls = e.id === selA ? "row-selected-a" : e.id === selB ? "row-selected-b" : "";
    return `<tr class="${rowCls}">
      <td class="mono-cell" style="color:#98a2b3">${i + 1}</td>
      <td><span class="event-id">${esc(e.id)}</span></td>
      <td><span class="host-tag" style="border-color:${hostColor(e.host)}55;color:${hostColor(e.host)}">${esc(e.host)}</span></td>
      <td class="time-cell">
        <div class="time-full">${fmtMs(e.ts_ms)}</div>
        <div class="time-raw">${e.ts_ms}</div>
      </td>
      <td><span class="type-tag type-${esc(e.type)}">${esc(e.type)}</span>
          <div class="event-msg">${esc(e.message || "")}</div></td>
      <td><div class="select-btns">
        <button class="btn btn-primary btn-tiny" data-set-a="${esc(e.id)}">设为 A</button>
        <button class="btn btn-secondary btn-tiny" data-set-b="${esc(e.id)}">设为 B</button>
      </div></td>
    </tr>`;
  }).join("");
}

function renderProbes() {
  const tbody = $("#probesTable tbody");
  const probes = state.ws.probes; // 原记录表只展示原始上传；补交在批次区展示
  if (!probes.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="empty-cell">本次未上传探测记录；跨主机事件核对将提示缺证（同主机事件仍可直接比较）。</td></tr>`;
    return;
  }
  tbody.innerHTML = probes.map((p) => {
    const bad = p.structural_issues && p.structural_issues.length;
    return `<tr>
      <td><span class="event-id">${esc(p.id)}</span></td>
      <td class="probe-src-dst"><span class="host-tag">${esc(p.src)}</span><span class="arrow">→</span><span class="host-tag">${esc(p.dst)}</span></td>
      <td class="time-cell"><div class="time-full">${fmtMs(p.t_req_send_src)}</div><div class="time-raw">${p.t_req_send_src}</div></td>
      <td class="time-cell"><div class="time-full">${fmtMs(p.t_req_recv_dst)}</div><div class="time-raw">${p.t_req_recv_dst}</div></td>
      <td class="time-cell"><div class="time-full">${fmtMs(p.t_resp_send_dst)}</div><div class="time-raw">${p.t_resp_send_dst}</div></td>
      <td class="time-cell"><div class="time-full">${fmtMs(p.t_resp_recv_src)}</div><div class="time-raw">${p.t_resp_recv_src}</div></td>
      <td class="mono-cell" style="font-weight:700">[${p.lower}, ${p.upper}]</td>
      <td>${bad
        ? `<span class="status-pill status-bad" title="${esc(p.structural_issues.map((x) => x.message).join("\n"))}">✗ 结构矛盾</span>`
        : `<span class="status-pill status-ok">✓ 可行</span>`}</td>
    </tr>`;
  }).join("");
}

function populateSelects() {
  const events = state.ws.events;
  const opts = events.map((e) =>
    `<option value="${esc(e.id)}">${esc(e.id)} ｜ ${esc(e.host)} ｜ ${fmtMs(e.ts_ms)}</option>`).join("");
  const aSel = $("#selectA"), bSel = $("#selectB");
  const prevA = aSel.value, prevB = bSel.value;
  aSel.innerHTML = opts;
  bSel.innerHTML = opts;
  // 默认选中样例中的头条事件对；否则取前两条。
  const defaultA = events.some((e) => e.id === "evt-gw-retry-01") ? "evt-gw-retry-01" : events[0]?.id;
  const defaultB = events.some((e) => e.id === "evt-ds-disconnect-01") ? "evt-ds-disconnect-01"
    : events.length > 1 ? events[1].id : events[0]?.id;
  aSel.value = events.some((e) => e.id === prevA) ? prevA : defaultA;
  bSel.value = events.some((e) => e.id === prevB) ? prevB : defaultB;
}

/* ---------------- 核对 ---------------- */
async function runCheck(aId, bId) {
  if (!state.ws) { toast("请先载入复盘数据", "error"); return; }
  // 配对样例工作区可能只有 logs 没有 events：事件核对无意义，静默返回
  // （配对面板会自行重算），避免补交批次操作后弹出误导性提示。
  if (!state.ws.events || !state.ws.events.length) return;
  aId = aId || $("#selectA").value;
  bId = bId || $("#selectB").value;
  if (!aId || !bId) { toast("请选择两条事件", "error"); return; }
  if (aId === bId) { toast("请选择两条不同的事件", "error"); return; }

  const btn = $("#checkBtn");
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner"></span> 推算中…`;
  $("#checkResult").innerHTML = `<div class="placeholder">正在按差分约束推算时间差范围…</div>`;
  $("#conflictPanel").innerHTML = "";
  try {
    const resp = await api("/api/check", { method: "POST", body: { event_a: aId, event_b: bId } });
    renderCheckResponse(resp);
    pushHistory(resp);
  } catch (e) {
    $("#checkResult").innerHTML = `<div class="verdict-card verdict-conflict">
      <div class="verdict-top"><span class="verdict-icon">⚠️</span>
      <span class="verdict-title">核对失败：${esc(e.message)}</span></div></div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "核对先后";
  }
}

function renderCheckResponse(resp) {
  const result = resp.result;
  $("#checkResult").innerHTML = resultCardHtml(result);

  // 冲突面板（含保留的原结论）
  let conflictHtml = "";
  if (result.status === "conflict") {
    conflictHtml = conflictsHtml(result.conflicts);
    if (resp.preserved_result) {
      conflictHtml += `<div class="anchor-box">
        <div class="anchor-title">🛟 已保留的原记录结论 <span class="chip chip-info">${esc(resp.base_result.verdict_label || "")}</span></div>
        ${resultCardHtml(resp.preserved_result)}
      </div>`;
    }
  } else if (resp.using === "merged" && resp.base_result &&
             (resp.base_result.status !== result.status ||
              JSON.stringify(resp.base_result.true_diff_range) !== JSON.stringify(result.true_diff_range))) {
    // 合并后范围变化时，展示原记录锚点，便于复盘对比。
    conflictHtml = `<div class="anchor-box">
      <div class="anchor-title">📌 原记录结论（校验前锚点，未删除）
        <span class="chip chip-muted">${esc(resp.base_result.verdict_label || "")} · ${fmtRange(resp.base_result.true_diff_range)}</span>
      </div>
      当前页面主结论已按校验通过的合并记录计算；原两跳结论为 ${fmtRange(resp.base_result.true_diff_range)}。
    </div>`;
  } else if (resp.pending_batches && resp.pending_batches.length) {
    conflictHtml = `<div class="anchor-box">
      <div class="anchor-title">⏳ 有 ${resp.pending_batches.length} 个补交批次待校验</div>
      当前结论依据<strong>原记录（及已通过的补交）</strong>计算；待校验补交未参与推算。
    </div>`;
  }
  $("#conflictPanel").innerHTML = conflictHtml;

  // 同步表格高亮与下拉
  $("#selectA").value = resp.event_a_id;
  $("#selectB").value = resp.event_b_id;
  renderEvents();
}

function pushHistory(resp) {
  const r = resp.result;
  state.history.unshift({
    time: new Date().toLocaleTimeString("zh-CN", { hour12: false }),
    a: resp.event_a_id, b: resp.event_b_id,
    status: r.status,
    range: r.true_diff_range ? fmtRange(r.true_diff_range) : "—",
    using: resp.using,
  });
  state.history = state.history.slice(0, 20);
  renderHistory();
}

function renderHistory() {
  const tbody = $("#historyTable tbody");
  if (!state.history.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">暂无核对记录</td></tr>`;
    return;
  }
  tbody.innerHTML = state.history.map((h, i) => {
    const meta = VERDICT_META[h.status] || VERDICT_META.error;
    return `<tr>
      <td class="mono-cell">${esc(h.time)}</td>
      <td class="event-id">${esc(h.a)}</td>
      <td class="event-id">${esc(h.b)}</td>
      <td class="h-verdict ${meta.hist}">${meta.icon} ${esc(meta.short)}</td>
      <td class="mono-cell">${esc(h.range)}</td>
      <td>${h.using === "merged" ? '<span class="status-pill status-sup">合并记录</span>' : '<span class="status-pill status-ok">原记录</span>'}</td>
      <td><button class="btn btn-ghost btn-tiny" data-recheck="${i}">重新核对</button></td>
    </tr>`;
  }).join("");
}

/* ---------------- 补交批次 ---------------- */
function renderBatches() {
  const box = $("#batchList");
  const batches = state.ws ? state.ws.batches : [];
  if (!batches.length) {
    box.innerHTML = `<div class="placeholder" style="padding:16px">暂无补交探测。可上传补交 JSON，或点击上方样例按钮体验“提交 → 校验 → 合并/拦截”流程。</div>`;
    return;
  }
  box.innerHTML = batches.map((b) => {
    const statusMap = {
      pending: ['<span class="status-pill status-bad" style="background:var(--amber-soft);color:var(--amber)">⏳ 待校验</span>',
        `<div class="verdict-inline pending">补交已提交，<strong>校验期间核对仍使用原记录</strong>；点击“执行校验”进行结构与全局一致性检查。</div>`],
      verified: ['<span class="status-pill status-ok">✓ 校验通过 · 已生效</span>',
        `<div class="verdict-inline ok">${esc(b.verification?.message || "校验通过，已合并")}（合并后共 ${b.verification?.merged_probe_count ?? b.probe_count} 条探测）</div>`],
      rejected: ['<span class="status-pill status-bad">✗ 校验未通过 · 未合并</span>',
        `<div class="verdict-inline bad">${esc(b.verification?.message || "校验未通过")}</div>`],
      withdrawn: ['<span class="status-pill status-wait" style="background:var(--slate-soft);color:var(--slate)">⏸ 已撤下 · 不参与推算</span>',
        `<div class="verdict-inline pending">${esc(b.verification?.message || "该生效批次已被撤下，事件核对与⑤日志配对已按剩余有效探测重算。")}</div>`],
    };
    const [badge, inline] = statusMap[b.status] || ["", ""];
    const issues = (b.issues || []).filter((i) => i.code !== "probe_id_generated" && i.code !== "event_id_generated");
    const batchConflicts = b.status === "rejected" ? (b.verification?.conflicts || [])
      : (b.status === "withdrawn" && b.verification?.reactivate_blocked ? (b.verification.conflicts || []) : []);
    return `<div class="batch-card" data-batch="${esc(b.id)}">
      <div class="batch-head">
        <span class="batch-name">📎 ${esc(b.filename)}</span>
        ${badge}
        <span class="batch-time">提交于 ${esc(b.created_at)}${b.verified_at ? " ｜ 校验于 " + esc(b.verified_at) : ""}${b.withdrawn_at ? " ｜ 撤下于 " + esc(b.withdrawn_at) : ""}</span>
        <span class="batch-actions">
          ${b.status === "pending" ? `<button class="btn btn-primary btn-sm" data-verify="${esc(b.id)}">执行校验</button>` : ""}
          ${b.status === "verified" ? `<button class="btn btn-secondary btn-sm" data-withdraw="${esc(b.id)}">撤下</button>` : ""}
          ${b.status === "withdrawn" ? `<button class="btn btn-primary btn-sm" data-reactivate="${esc(b.id)}">重新生效</button>` : ""}
          <button class="btn btn-danger-ghost btn-sm" data-discard="${esc(b.id)}">丢弃</button>
        </span>
      </div>
      <div class="batch-body">
        <div class="batch-probe-ids">${b.probe_ids.map((id) => `<span class="host-chip">${esc(id)}</span>`).join("")}</div>
        ${issues.length ? `<div class="msg msg-warn" style="margin:6px 0">⚠️ <div><ul>${issues.map((i) => `<li>${esc(i.message)}</li>`).join("")}</ul></div></div>` : ""}
        ${inline}
        ${batchConflicts.length ? conflictsHtml(batchConflicts) : ""}
      </div>
    </div>`;
  }).join("");
}

async function submitSupplementFile(file) {
  if (!state.ws) { toast("请先载入主复盘数据，再提交补交探测", "error"); return; }
  if (!file) return;
  const fd = new FormData();
  fd.append("probes", file);
  try {
    const resp = await api("/api/supplements", { method: "POST", body: fd });
    applyWorkspace(resp);
    toast(`补交批次 ${resp.batch.id.slice(0, 12)} 已提交，等待校验`, "ok");
  } catch (e) {
    toast("补交提交失败：" + e.message, "error");
  }
}

async function loadSupplementSample(key) {
  if (!state.ws) { toast("请先点击“一键载入内置样例”建立复盘", "error"); return; }
  try {
    const resp = await api("/api/supplements", { method: "POST", body: { sample: key } });
    applyWorkspace(resp);
    toast(`已载入补交样例：${key}（待校验）`, "ok");
  } catch (e) {
    toast("载入补交样例失败：" + e.message, "error");
  }
}

async function verifyBatch(bid) {
  try {
    const resp = await api(`/api/supplements/${encodeURIComponent(bid)}/verify`, { method: "POST", body: {} });
    applyWorkspace(resp);
    const b = resp.batch;
    if (b.status === "verified") {
      toast("校验通过，已合并；后续核对使用合并记录", "ok");
    } else {
      toast("校验未通过：发现相互冲突的探测，原结论保留", "error");
    }
    await runCheck();
  } catch (e) {
    toast("校验请求失败：" + e.message, "error");
  }
}

async function discardBatch(bid) {
  if (!confirm("确定丢弃该补交批次？")) return;
  try {
    const resp = await api(`/api/supplements/${encodeURIComponent(bid)}/discard`, { method: "POST", body: {} });
    applyWorkspace(resp);
    toast("批次已丢弃", "ok");
    await runCheck();
  } catch (e) {
    toast("丢弃失败：" + e.message, "error");
  }
}

async function withdrawBatch(bid) {
  if (!confirm("撤下该已生效批次？撤下后它不再参与核对与配对，页面将按剩余有效探测重算。")) return;
  try {
    const resp = await api(`/api/supplements/${encodeURIComponent(bid)}/withdraw`, { method: "POST", body: {} });
    applyWorkspace(resp);
    toast("生效批次已撤下，配对与核对已按新证据重算", "ok");
    await runCheck();
  } catch (e) {
    toast("撤下失败：" + e.message, "error");
  }
}

async function reactivateBatch(bid) {
  try {
    const resp = await api(`/api/supplements/${encodeURIComponent(bid)}/reactivate`, { method: "POST", body: {} });
    applyWorkspace(resp);
    if (resp.conflicts && resp.conflicts.length) {
      toast("重新生效失败：合并后探测矛盾，批次保持撤下", "error");
    } else {
      toast("批次已重新生效，配对与核对已重算", "ok");
    }
    await runCheck();
  } catch (e) {
    toast("重新生效失败：" + e.message, "error");
  }
}

/* ---------------- ⑤ 同接口日志配对 ---------------- */
const PAIR_MAX_PER_SIDE = 12;

function pairShortId(id) {
  const s = String(id || "");
  const stripped = s.replace(/^log-(gw|ds)-pay-/, "").replace(/^log-/, "");
  return stripped.length > 22 ? stripped.slice(0, 21) + "…" : stripped;
}

function pairStatusMap() {
  const map = new Map();
  const res = state.pair.resp && state.pair.resp.result;
  if (res && res.status === "ok" && Array.isArray(res.logs)) {
    for (const l of res.logs) map.set(l.id, l);
  }
  return map;
}

function renderPairLogList(container, logs, side) {
  const selected = side === "forward" ? state.pair.fwd : state.pair.recv;
  const statusMap = pairStatusMap();
  if (!logs.length) {
    container.innerHTML = `<div class="pair-list-empty">${side === "forward" ? "没有 direction=forward 的网关转发日志" : "没有 direction=receive 的下游接收日志"}</div>`;
    return;
  }
  container.innerHTML = logs.map((l) => {
    const st = statusMap.get(l.id);
    const checked = selected.has(l.id) ? "checked" : "";
    const badge = st
      ? (st.status === "confirmed"
        ? `<span class="status-pill status-ok pair-row-badge">✓ 已确认</span>`
        : `<span class="status-pill status-wait pair-row-badge">待查</span>`)
      : "";
    const rowCls = st && st.status === "confirmed" ? "pair-log-item is-confirmed" : "";
    return `<label class="pair-log-item ${rowCls}" title="${esc(l.message || l.id)}">
      <input type="checkbox" data-pair-check="${side}" value="${esc(l.id)}" ${checked} />
      <span class="pli-body">
        <span class="pli-line1">
          <span class="event-id">${esc(l.id)}</span>
          ${badge}
        </span>
        <span class="pli-line2">
          <span class="host-tag" style="border-color:${hostColor(l.host)}55;color:${hostColor(l.host)}">${esc(l.host)}</span>
          <span class="pli-iface">${esc(l.interface || "（未标注接口）")}</span>
          <span class="mono pli-time">${fmtMs(l.ts_ms)} · ${l.ts_ms}</span>
        </span>
        ${l.message ? `<span class="pli-msg">${esc(l.message)}</span>` : ""}
      </span>
    </label>`;
  }).join("");
}

function pairSideLogs(side) {
  const ws = state.ws;
  const logs = (ws && ws.logs) || [];
  const dir = side === "forward" ? "forward" : "receive";
  const filtered = logs.filter((l) => l.direction === dir);
  const iface = state.pair.interfaceFilter;
  return iface ? filtered.filter((l) => l.interface === iface) : filtered;
}

function renderPairLists() {
  const ws = state.ws;
  if (!ws) return;
  renderPairLogList($("#pairFwdList"), pairSideLogs("forward"), "forward");
  renderPairLogList($("#pairRecvList"), pairSideLogs("receive"), "receive");
  updatePairCounts();
}

function updatePairCounts() {
  $("#pairFwdCount").textContent = `已选 ${state.pair.fwd.size}/${PAIR_MAX_PER_SIDE}`;
  $("#pairRecvCount").textContent = `已选 ${state.pair.recv.size}/${PAIR_MAX_PER_SIDE}`;
  $("#pairFwdCount").classList.toggle("count-over", state.pair.fwd.size > PAIR_MAX_PER_SIDE);
  $("#pairRecvCount").classList.toggle("count-over", state.pair.recv.size > PAIR_MAX_PER_SIDE);
}

function renderPairEvidence() {
  const bar = $("#pairEvidenceBar");
  const ws = state.ws;
  if (!ws) { bar.innerHTML = `<div class="pair-evidence-empty">尚未载入工作区。</div>`; return; }
  const res = state.pair.resp && state.pair.resp.result;
  const batches = ws.batches || [];
  const verified = batches.filter((b) => b.status === "verified");
  const withdrawn = batches.filter((b) => b.status === "withdrawn");
  const pending = batches.filter((b) => b.status === "pending");
  let html = `<div class="pe-title">🧭 对时证据（当前生效）</div>`;
  if (res && res.status === "ok") {
    html += `<div class="pe-row">${esc(res.host_forward)} → ${esc(res.host_receive)}：共享偏差 δ ∈ <strong>[${res.skew_range_ms[0]}, ${res.skew_range_ms[1]}]</strong> ms${res.skew_same_host ? "（同主机抵消）" : ""}</div>`;
  } else if (res && (res.status === "conflict")) {
    html += `<div class="pe-row pe-bad">生效探测矛盾，无可行偏差区间（配对已清空）</div>`;
  } else if (res && res.status === "missing_evidence") {
    html += `<div class="pe-row pe-warn">两主机间探测不连通，偏差区间无法限定（配对已清空）</div>`;
  } else {
    const g = ws.graph || {};
    html += `<div class="pe-row">有效探测 ${g.probe_count ?? (ws.effective_probe_ids || []).length} 条；载入/计算后显示网关↔下游偏差区间。</div>`;
  }
  html += `<div class="pe-batches">
    <span class="status-pill status-ok">原记录 ${(ws.probes || []).length} 条</span>
    ${verified.map((b) => `<span class="status-pill status-sup" title="${esc(b.id)}">✓ 生效补交 ${esc((b.probe_ids || []).length)} 条</span>`).join("")}
    ${withdrawn.map((b) => `<span class="status-pill status-wait" title="${esc(b.id)}">⏸ 已撤下 ${esc((b.probe_ids || []).length)} 条</span>`).join("")}
    ${pending.map((b) => `<span class="status-pill status-pending">⏳ 待校验 ${esc((b.probe_ids || []).length)} 条</span>`).join("")}
  </div>`;
  bar.innerHTML = html;
}

function renderPairing() {
  const ws = state.ws;
  if (!ws || !$("#pairFwdList")) return;
  const p = state.pair;
  const logs = ws.logs || [];
  $("#pairLogCount").textContent = logs.length;

  // 工作区切换（载入新样例/上传/恢复会话）：重置选择并应用样例自带默认值。
  if (p.wsId !== ws.id) {
    p.wsId = ws.id;
    p.fwd = new Set();
    p.recv = new Set();
    p.resp = null;
    p.armed = false;
    p.interfaceFilter = "";
    // 填充接口过滤下拉（按出现顺序去重）。
    const ifaces = [];
    for (const l of logs) {
      const ic = l.interface || "";
      if (ic && !ifaces.includes(ic)) ifaces.push(ic);
    }
    const ifSel = $("#pairInterfaceFilter");
    if (ifSel) {
      ifSel.innerHTML = `<option value="">全部接口（请人工确保两侧选的是同一接口）</option>` +
        ifaces.map((ic) => `<option value="${esc(ic)}">${esc(ic)}</option>`).join("");
      ifSel.value = "";
    }
    const d = ws.pairing_defaults || {};
    const byId = new Map(logs.map((l) => [l.id, l]));
    if (Array.isArray(d.forward_ids)) d.forward_ids.forEach((id) => { if (byId.has(id)) p.fwd.add(String(id)); });
    if (Array.isArray(d.receive_ids)) d.receive_ids.forEach((id) => { if (byId.has(id)) p.recv.add(String(id)); });
    if (Number.isFinite(Number(d.latency_low))) p.latLow = Number(d.latency_low);
    if (Number.isFinite(Number(d.latency_high))) p.latHigh = Number(d.latency_high);
    if (p.fwd.size && p.recv.size) p.armed = true;
    $("#pairConflictPanel").innerHTML = "";
    if (p.armed) {
      $("#pairResult").innerHTML = `<div class="placeholder"><span class="spinner" style="border-color:rgba(47,95,224,.35);border-top-color:var(--primary)"></span> 已应用样例默认选择，正在按当前生效探测计算配对…</div>`;
    } else if (!logs.length) {
      $("#pairResult").innerHTML = `<div class="placeholder">当前工作区没有配对日志。点击上方「📦 载入配对样例」体验“歧义配对 → 补交收紧 → 撤下重算”，或上传含 <code>logs</code>（每条含 <code>id / host / ts_ms / interface / direction=forward|receive</code>）的 JSON 合并包。</div>`;
    } else {
      $("#pairResult").innerHTML = `<div class="placeholder">请勾选两侧同一接口的日志（每边最多 12 条）并填写耗时范围，然后点击「计算最大配对」。</div>`;
    }
  }

  $("#pairLatLow").value = p.latLow;
  $("#pairLatHigh").value = p.latHigh;

  const fwdLogs = logs.filter((l) => l.direction === "forward");
  const recvLogs = logs.filter((l) => l.direction === "receive");
  const fHosts = [...new Set(fwdLogs.map((l) => l.host))];
  const rHosts = [...new Set(recvLogs.map((l) => l.host))];
  $("#pairFwdHost").textContent = fHosts.length ? `· ${fHosts.join(", ")}` : "";
  $("#pairRecvHost").textContent = rHosts.length ? `· ${rHosts.join(", ")}` : "";

  renderPairLists();
  renderPairEvidence();

  // 同一工作区的证据变化（校验生效/撤下/重新生效）或新样例默认值：自动重算。
  if (p.armed && p.fwd.size && p.recv.size) {
    void solvePairing({ auto: true });
  }
}

function syncPairRangeFromInputs() {
  const lo = parseInt($("#pairLatLow").value, 10);
  const hi = parseInt($("#pairLatHigh").value, 10);
  if (Number.isFinite(lo)) state.pair.latLow = lo;
  if (Number.isFinite(hi)) state.pair.latHigh = hi;
}

async function solvePairing(opts = {}) {
  const p = state.pair;
  if (!state.ws) { toast("请先载入复盘数据", "error"); return; }
  syncPairRangeFromInputs();
  if (!p.fwd.size || !p.recv.size) {
    if (!opts.auto) toast("请至少各选择一条转发与接收日志", "error");
    return;
  }
  if (!Number.isFinite(p.latLow) || !Number.isFinite(p.latHigh) || p.latLow > p.latHigh) {
    toast("请填写合法的单程耗时范围（下界 ≤ 上界，整数毫秒）", "error");
    return;
  }
  const btn = $("#pairSolveBtn");
  if (!opts.auto) {
    btn.disabled = true;
    btn.innerHTML = `<span class="spinner"></span> 配对求解中…`;
  }
  try {
    const data = await api("/api/pairing/solve", {
      method: "POST",
      body: {
        forward_ids: Array.from(p.fwd),
        receive_ids: Array.from(p.recv),
        latency_low: p.latLow,
        latency_high: p.latHigh,
      },
    });
    p.resp = data;
    renderPairResult(data);
    renderPairLists();
    renderPairEvidence();
  } catch (e) {
    p.resp = null;
    $("#pairConflictPanel").innerHTML = "";
    $("#pairResult").innerHTML = `<div class="verdict-card verdict-conflict">
      <div class="verdict-top"><span class="verdict-icon">⚠️</span>
      <span class="verdict-title">配对计算失败：${esc(e.message)}</span></div>
      <div class="verdict-sub">请检查选择数量（每边 ≤ 12）、日志是否属于当前工作区与耗时范围是否合法。</div></div>`;
    if (!opts.auto) toast("配对计算失败：" + e.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "计算最大配对";
  }
}

function pairDiagram(res) {
  const logs = res.logs || [];
  const left = logs.filter((l) => l.side === "forward");
  const right = logs.filter((l) => l.side === "receive");
  const W = 920;
  const rowH = 42;
  const H = Math.max(300, Math.max(left.length, right.length) * rowH + 56);
  const xL = 235, xR = 685, y0 = 34;
  const yFor = (i, n) => y0 + i * ((H - 64) / Math.max(1, n - 1 || 1)) + 10;
  const pos = new Map();
  left.forEach((l, i) => pos.set(l.id, { x: xL, y: yFor(i, left.length), side: "l" }));
  right.forEach((l, i) => pos.set(l.id, { x: xR, y: yFor(i, right.length), side: "r" }));

  const confirmed = new Set(res.confirmed_pairs.map((e) => `${e.forward_id}~~${e.receive_id}`));
  const canonical = new Set((res.matching || []).map((e) => `${e.forward_id}~~${e.receive_id}`));
  let lines = "";
  for (const e of res.edges || []) {
    if (!e.eligible) continue;
    const a = pos.get(e.forward_id), b = pos.get(e.receive_id);
    if (!a || !b) continue;
    const key = `${e.forward_id}~~${e.receive_id}`;
    let cls = "pd-edge";
    let stroke = "#94a3b8", width = 1.3, op = 0.5;
    if (confirmed.has(key)) { stroke = "#15803d"; width = 3.2; op = 0.95; cls = "pd-edge-confirmed"; }
    else if (canonical.has(key)) { stroke = "#b45309"; width = 2.2; op = 0.85; cls = "pd-edge-canon"; }
    lines += `<line class="${cls}" x1="${a.x}" y1="${a.y}" x2="${b.x}" y2="${b.y}"
      stroke="${stroke}" stroke-width="${width}" opacity="${op}"
      ${canonical.has(key) && !confirmed.has(key) ? 'stroke-dasharray="7 5"' : ""}>
      <title>${esc(pairShortId(e.forward_id))} ↔ ${esc(pairShortId(e.receive_id))}｜Δ=${e.delta_local_ms}ms｜换算耗时 ${fmtRange(e.latency_interval_ms)}｜填写 ${fmtRange(e.user_range_ms)}${e.forced ? "｜已确认" : ""}</title></line>`;
  }
  const nodes = logs.map((l) => {
    const p = pos.get(l.id);
    if (!p) return "";
    const isConf = l.status === "confirmed";
    const fill = isConf ? "#15803d" : "#ffffff";
    const stroke = isConf ? "#15803d" : "#94a3b8";
    const label = pairShortId(l.id);
    const time = l.ts_ms;
    if (p.side === "l") {
      return `<circle cx="${p.x}" cy="${p.y}" r="7" fill="${fill}" stroke="${stroke}" stroke-width="2.4"/>
        <text x="${p.x - 14}" y="${p.y - 2}" text-anchor="end" class="pd-label ${isConf ? "pd-label-conf" : ""}">${esc(label)}</text>
        <text x="${p.x - 14}" y="${p.y + 13}" text-anchor="end" class="pd-time">${time}</text>`;
    }
    return `<circle cx="${p.x}" cy="${p.y}" r="7" fill="${fill}" stroke="${stroke}" stroke-width="2.4"/>
      <text x="${p.x + 14}" y="${p.y - 2}" text-anchor="start" class="pd-label ${isConf ? "pd-label-conf" : ""}">${esc(label)}</text>
      <text x="${p.x + 14}" y="${p.y + 13}" text-anchor="start" class="pd-time">${time}</text>`;
  }).join("");

  return `<svg class="pair-diagram" viewBox="0 0 ${W} ${H}" role="img" aria-label="两侧日志配对二分图">
    <text x="${xL}" y="18" text-anchor="middle" class="pd-side-title">网关转发（${left.length}）</text>
    <text x="${xR}" y="18" text-anchor="middle" class="pd-side-title">下游接收（${right.length}）</text>
    ${lines}${nodes}
  </svg>
  <div class="pd-legend">
    <span><i class="pd-swatch" style="background:#15803d"></i> 已确认对（所有最大配法必经）</span>
    <span><i class="pd-swatch pd-swatch-dash" style="border-top:3px dashed #b45309"></i> 一个确定性最大配法中的待查对</span>
    <span><i class="pd-swatch" style="background:#94a3b8;opacity:.6"></i> 其他候选边</span>
  </div>`;
}

function pairEdgeRow(e) {
  return `<tr class="${e.forced ? "pair-row-confirmed" : ""}">
    <td>${e.forced
      ? '<span class="status-pill status-ok">✓ 已确认</span>'
      : (e.in_display_matching ? '<span class="status-pill status-wait">待查 · 当前配法</span>'
        : '<span class="status-pill status-pending">候选</span>')}</td>
    <td><span class="event-id">${esc(e.forward_id)}</span><div class="event-msg">${esc(e.forward.host)} · ${fmtMs(e.forward.ts_ms)}</div></td>
    <td><span class="event-id">${esc(e.receive_id)}</span><div class="event-msg">${esc(e.receive.host)} · ${fmtMs(e.receive.ts_ms)}</div></td>
    <td class="mono-cell">${e.delta_local_ms}</td>
    <td class="mono-cell">${fmtRange(e.latency_interval_ms)}</td>
    <td class="mono-cell">${e.range_overlap_ms ? fmtRange(e.range_overlap_ms) : "—"}</td>
    <td class="mono-cell">${e.feasible_skew_range_ms ? fmtRange(e.feasible_skew_range_ms) : "—"}</td>
  </tr>`;
}

function renderPairResult(data) {
  const res = data.result;
  const panel = $("#pairResult");
  const conflictBox = $("#pairConflictPanel");
  if (res.status === "conflict") {
    conflictBox.innerHTML = conflictsHtml(res.conflicts || []);
    panel.innerHTML = `<div class="verdict-card verdict-conflict pair-cleared-card" data-pair-cleared="conflict">
      <div class="verdict-top"><span class="verdict-icon">⛔</span>
      <span class="verdict-title">对时证据互相矛盾，已清空配对</span></div>
      <div class="verdict-sub">${esc(res.message)}</div>
      <div class="method-box">涉及主机：${esc(res.host_forward)} ↔ ${esc(res.host_receive)}；有效探测 ${(res.effective_probe_ids || []).length} 条。
        冲突探测明细见下方红色面板；处理后（撤下/丢弃矛盾批次或修正记录）本页会按新证据自动重算。</div>
    </div>`;
    return;
  }
  if (res.status === "missing_evidence") {
    const reach = res.host_reachability || {};
    conflictBox.innerHTML = "";
    panel.innerHTML = `<div class="verdict-card verdict-missing pair-cleared-card" data-pair-cleared="missing">
      <div class="verdict-top"><span class="verdict-icon">🧭</span>
      <span class="verdict-title">对时证据不足，已清空配对</span></div>
      <div class="verdict-sub">${esc(res.message)}</div>
      <div class="method-box">
        ${esc(reach.from_a_host || res.host_forward)} 当前可达：${(reach.reachable || []).map(esc).join("、") || "（无）"}<br/>
        ${esc(reach.from_b_host || res.host_receive)} 当前可达：${(reach.reachable_b || reach.reachable || []).map(esc).join("、") || "（无）"}
      </div>
    </div>`;
    return;
  }
  if (res.status === "multiple_hosts") {
    conflictBox.innerHTML = "";
    panel.innerHTML = `<div class="verdict-card verdict-undetermined pair-cleared-card" data-pair-cleared="hosts">
      <div class="verdict-top"><span class="verdict-icon">🧩</span>
      <span class="verdict-title">每侧需要收敛到同一台主机</span></div>
      <div class="verdict-sub">${esc(res.message)}</div>
    </div>`;
    return;
  }

  conflictBox.innerHTML = "";
  const pendingLogs = (res.logs || []).filter((l) => l.status === "pending");
  const confirmedLogCount = (res.logs || []).filter((l) => l.status === "confirmed").length;
  const nonForcedEligible = (res.edges || []).filter((e) => e.eligible && !e.forced);
  const metrics = `
    <div class="result-grid pair-metrics">
      <div class="metric metric-max"><div class="m-label">最多可配对数</div>
        <div class="m-value">${res.max_pairs} <span class="m-unit">对</span></div></div>
      <div class="metric"><div class="m-label">已确认对（所有最大配法必经）</div>
        <div class="m-value" style="color:var(--green)">${res.confirmed_count} <span class="m-unit">对</span></div></div>
      <div class="metric"><div class="m-label">已确认日志 / 待查日志</div>
        <div class="m-value">${confirmedLogCount} / ${pendingLogs.length}</div></div>
      <div class="metric"><div class="m-label">共享偏差 δ 区间（生效探测）</div>
        <div class="m-value" style="font-size:13.5px">${fmtRange(res.skew_range_ms)} ms</div></div>
      <div class="metric"><div class="m-label">填写单程耗时范围</div>
        <div class="m-value" style="font-size:13.5px">${fmtRange(res.latency_range_ms)} ms（含端点）</div></div>
    </div>`;

  const confirmedTable = res.confirmed_pairs.length ? `
    <div class="pair-section">
      <h3 class="pair-section-title confirmed-title">✓ 已确认日志对（${res.confirmed_pairs.length}）<small>在所有达到 ${res.max_pairs} 对的配法中都出现</small></h3>
      <div class="table-wrap"><table class="data-table pair-table">
        <thead><tr><th>判定</th><th>网关转发日志</th><th>下游接收日志</th><th>本地 Δ (ms)</th><th>换算单程耗时区间</th><th>与填写范围交集</th><th>可行 δ 交集</th></tr></thead>
        <tbody>${res.confirmed_pairs.map(pairEdgeRow).join("")}</tbody>
      </table></div>
    </div>` : `<div class="pair-section"><h3 class="pair-section-title confirmed-title">✓ 已确认日志对（0）</h3>
      <div class="placeholder" style="padding:16px">当前候选图中没有任何边出现在全部最大配法里；所有入选日志均为待查，请结合候选边人工复核或收紧耗时范围/补充对时探测。</div></div>`;

  const candidateTable = nonForcedEligible.length ? `
    <div class="pair-section">
      <h3 class="pair-section-title pending-title">◌ 待查候选边（${nonForcedEligible.length}）<small>出现在部分最大配法中，或属于一个确定性最大配法</small></h3>
      <div class="table-wrap"><table class="data-table pair-table">
        <thead><tr><th>判定</th><th>网关转发日志</th><th>下游接收日志</th><th>本地 Δ (ms)</th><th>换算单程耗时区间</th><th>与填写范围交集</th><th>可行 δ 交集</th></tr></thead>
        <tbody>${nonForcedEligible.map(pairEdgeRow).join("")}</tbody>
      </table></div>
    </div>` : "";

  const pendingChips = pendingLogs.length ? `
    <div class="pair-section">
      <h3 class="pair-section-title pending-title">⏳ 待查日志（${pendingLogs.length}）</h3>
      <div class="pending-chip-grid">
        ${pendingLogs.map((l) => `
          <span class="pending-chip" title="${esc(l.message || l.id)}">
            <span class="status-pill status-wait">待查</span>
            <span class="event-id">${esc(l.id)}</span>
            <span class="host-tag">${esc(l.host)}</span>
            <span class="mono">${l.ts_ms}</span>
            <span class="pending-partner">${l.candidate_degree === 0 ? "无候选边" : `候选 ${l.candidate_degree} 条${l.canonical_partner_id ? " · 配法建议 " + esc(pairShortId(l.canonical_partner_id)) : ""}`}</span>
          </span>`).join("")}
      </div>
    </div>` : `<div class="pair-section"><h3 class="pair-section-title confirmed-title">✓ 全部入选日志均已确认</h3></div>`;

  const commonNote = res.canonical_common_skew_ms
    ? `<div class="method-box">当前确定性最大配法可由<strong>同一个</strong>偏差取值解释：δ ∈ ${fmtRange(res.canonical_common_skew_ms)} ms（与探测区间 ${fmtRange(res.skew_range_ms)} 的交集）。</div>`
    : `<div class="method-box pair-common-warn">注意：Kuhn 给出的确定性最大配法中各对所需的偏差区间没有公共交集（即该配法不能由单一共享 δ 同时解释）；这正是存在配对歧义的表现——这些边均未被标为已确认，请以绿色已确认对为准并参考候选边人工裁定。</div>`;

  panel.innerHTML = `
    <div class="pair-result-head">
      <div class="pair-big-number">${res.max_pairs}<span>对 · 最多可配</span></div>
      <div class="pair-result-msg">${esc(res.message)}</div>
    </div>
    ${metrics}
    <div class="pair-diagram-wrap">${pairDiagram(res)}</div>
    ${commonNote}
    ${confirmedTable}
    ${candidateTable}
    ${pendingChips}`;
}

async function loadPairingSample(key) {
  if (!key) return;
  try {
    const resp = await api("/api/workspace/load", { method: "POST", body: { sample: key } });
    state.history = [];
    applyWorkspace(resp);
    flashMessages("#loadMessages", resp.issues || [], "msg-warn");
    const label = key === "pairing" ? "配对样例（歧义+证据变化）" : key === "pairing_conflict" ? "矛盾证据配对样例" : "缺证配对样例";
    toast(`已载入${label}，配对已按默认设置计算`, "ok");
    $("#pairingCard").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (e) {
    toast("配对样例载入失败：" + e.message, "error");
  }
}

/* ---------------- 主数据上传 ---------------- */
async function uploadMainData() {
  const evFile = $("#eventsFile").files[0];
  const prFile = $("#probesFile").files[0];
  if (!evFile && !prFile) { toast("请至少选择事件日志或探测记录文件", "error"); return; }
  const fd = new FormData();
  if (evFile) fd.append("events", evFile);
  if (prFile) fd.append("probes", prFile);
  try {
    const resp = await api("/api/workspace/upload", { method: "POST", body: fd });
    state.history = [];
    applyWorkspace(resp);
    flashMessages("#loadMessages", resp.issues || [], "msg-warn");
    toast("复盘数据已建立", "ok");
    await runCheck();
  } catch (e) {
    toast("上传失败：" + e.message, "error");
    flashMessages("#loadMessages", [{ message: e.message }], "msg-error");
  }
}

async function loadMainSample() {
  try {
    const resp = await api("/api/workspace/load", { method: "POST", body: { sample: "incident" } });
    state.history = [];
    applyWorkspace(resp);
    flashMessages("#loadMessages", resp.issues || [], "msg-warn");
    toast("内置样例已载入：默认核对网关重试 vs 下游断连", "ok");
    await runCheck("evt-gw-retry-01", "evt-ds-disconnect-01");
  } catch (e) {
    toast("样例载入失败：" + e.message, "error");
  }
}

/* ---------------- 事件绑定 ---------------- */
function bindEvents() {
  $("#loadSampleBtn").addEventListener("click", loadMainSample);
  $("#reloadSampleBtn").addEventListener("click", loadMainSample);
  $("#uploadBtn").addEventListener("click", uploadMainData);
  $("#checkBtn").addEventListener("click", () => runCheck());
  $("#swapBtn").addEventListener("click", () => {
    const a = $("#selectA").value, b = $("#selectB").value;
    $("#selectA").value = b;
    $("#selectB").value = a;
    renderEvents();
    runCheck();
  });
  $("#selectA").addEventListener("change", renderEvents);
  $("#selectB").addEventListener("change", renderEvents);

  // 事件表 A/B 按钮（事件委托）
  $("#eventsTable tbody").addEventListener("click", (ev) => {
    const aBtn = ev.target.closest("[data-set-a]");
    const bBtn = ev.target.closest("[data-set-b]");
    if (aBtn) { $("#selectA").value = aBtn.dataset.setA; renderEvents(); runCheck(); }
    if (bBtn) { $("#selectB").value = bBtn.dataset.setB; renderEvents(); runCheck(); }
  });

  $("#submitSupplementBtn").addEventListener("click", () => submitSupplementFile($("#supplementFile").files[0]));
  $("#supplementFile").addEventListener("change", (e) => {
    if (e.target.files[0]) submitSupplementFile(e.target.files[0]).then(() => { e.target.value = ""; });
  });
  $$("[data-sample]").forEach((btn) =>
    btn.addEventListener("click", () => loadSupplementSample(btn.dataset.sample)));

  // 批次列表操作委托
  $("#batchList").addEventListener("click", (ev) => {
    const v = ev.target.closest("[data-verify]");
    const d = ev.target.closest("[data-discard]");
    const w = ev.target.closest("[data-withdraw]");
    const r = ev.target.closest("[data-reactivate]");
    if (v) verifyBatch(v.dataset.verify);
    if (d) discardBatch(d.dataset.discard);
    if (w) withdrawBatch(w.dataset.withdraw);
    if (r) reactivateBatch(r.dataset.reactivate);
  });

  // ⑤ 配对面板事件
  $("#pairSolveBtn").addEventListener("click", () => solvePairing());
  $("#pairLatLow").addEventListener("change", () => {
    syncPairRangeFromInputs();
    if (state.pair.armed) solvePairing();
  });
  $("#pairLatHigh").addEventListener("change", () => {
    syncPairRangeFromInputs();
    if (state.pair.armed) solvePairing();
  });
  $("#pairFwdList").addEventListener("change", (ev) => {
    const cb = ev.target.closest('input[data-pair-check="forward"]');
    if (!cb) return;
    const id = cb.value;
    if (cb.checked) {
      if (state.pair.fwd.size >= PAIR_MAX_PER_SIDE) {
        cb.checked = false;
        toast(`每边最多选择 ${PAIR_MAX_PER_SIDE} 条日志`, "error");
        return;
      }
      state.pair.fwd.add(id);
    } else {
      state.pair.fwd.delete(id);
    }
    state.pair.armed = true;
    updatePairCounts();
    solvePairing();
  });
  $("#pairRecvList").addEventListener("change", (ev) => {
    const cb = ev.target.closest('input[data-pair-check="receive"]');
    if (!cb) return;
    const id = cb.value;
    if (cb.checked) {
      if (state.pair.recv.size >= PAIR_MAX_PER_SIDE) {
        cb.checked = false;
        toast(`每边最多选择 ${PAIR_MAX_PER_SIDE} 条日志`, "error");
        return;
      }
      state.pair.recv.add(id);
    } else {
      state.pair.recv.delete(id);
    }
    state.pair.armed = true;
    updatePairCounts();
    solvePairing();
  });
  $("#pairFwdAll").addEventListener("click", () => {
    state.pair.fwd = new Set(pairSideLogs("forward").slice(0, PAIR_MAX_PER_SIDE).map((l) => l.id));
    state.pair.armed = true;
    renderPairLists();
    solvePairing();
  });
  $("#pairRecvAll").addEventListener("click", () => {
    state.pair.recv = new Set(pairSideLogs("receive").slice(0, PAIR_MAX_PER_SIDE).map((l) => l.id));
    state.pair.armed = true;
    renderPairLists();
    solvePairing();
  });
  $("#pairInterfaceFilter").addEventListener("change", (ev) => {
    state.pair.interfaceFilter = ev.target.value || "";
    renderPairLists();
  });
  $("#pairFwdClear").addEventListener("click", () => {
    state.pair.fwd = new Set();
    state.pair.resp = null;
    renderPairLists();
    renderPairEvidence();
    $("#pairResult").innerHTML = `<div class="placeholder">已清空转发侧选择。</div>`;
    $("#pairConflictPanel").innerHTML = "";
  });
  $("#pairRecvClear").addEventListener("click", () => {
    state.pair.recv = new Set();
    state.pair.resp = null;
    renderPairLists();
    renderPairEvidence();
    $("#pairResult").innerHTML = `<div class="placeholder">已清空接收侧选择。</div>`;
    $("#pairConflictPanel").innerHTML = "";
  });
  $$("[data-pair-sample]").forEach((btn) =>
    btn.addEventListener("click", () => loadPairingSample(btn.dataset.pairSample)));
  $("#pairSampleBtn").addEventListener("click", () => loadPairingSample("pairing"));

  // 历史重新核对
  $("#historyTable tbody").addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-recheck]");
    if (!btn) return;
    const h = state.history[Number(btn.dataset.recheck)];
    if (h) {
      $("#selectA").value = h.a;
      $("#selectB").value = h.b;
      runCheck(h.a, h.b);
      $("#checkCard").scrollIntoView({ behavior: "smooth", block: "start" });
    }
  });

  // 拖拽上传 JSON 到载入区
  const zone = $("#dropZone");
  ["dragenter", "dragover"].forEach((t) => zone.addEventListener(t, (e) => {
    e.preventDefault(); zone.classList.add("dragover");
  }));
  ["dragleave", "drop"].forEach((t) => zone.addEventListener(t, (e) => {
    e.preventDefault(); zone.classList.remove("dragover");
  }));
  zone.addEventListener("drop", async (e) => {
    const files = Array.from(e.dataTransfer.files || []).filter((f) => f.name.endsWith(".json"));
    if (!files.length) { toast("请拖入 .json 文件", "error"); return; }
    let events = [], probes = [], logs = [];
    for (const f of files) {
      try {
        const data = JSON.parse(await f.text());
        if (Array.isArray(data)) {
          const looksLikeProbe = data.some((x) => x && ("t_req_send_src" in x || "req_send_src" in x || "t1" in x));
          const looksLikeLog = data.some((x) => x && (("direction" in x) || ("interface" in x) || ("path" in x)) && !("t_req_send_src" in x));
          if (looksLikeProbe) probes.push(...data);
          else if (looksLikeLog) logs.push(...data);
          else events.push(...data);
        } else if (data && typeof data === "object") {
          if (Array.isArray(data.events)) events.push(...data.events);
          if (Array.isArray(data.probes)) probes.push(...data.probes);
          if (Array.isArray(data.event_logs)) events.push(...data.event_logs);
          if (Array.isArray(data.probe_records)) probes.push(...data.probe_records);
          if (Array.isArray(data.logs)) logs.push(...data.logs);
          if (Array.isArray(data.log_records)) logs.push(...data.log_records);
          if (Array.isArray(data.forward_logs)) logs.push(...data.forward_logs.map((x) => ({ ...x, direction: x.direction || "forward" })));
          if (Array.isArray(data.receive_logs)) logs.push(...data.receive_logs.map((x) => ({ ...x, direction: x.direction || "receive" })));
        }
      } catch (err) { toast(`文件 ${f.name} JSON 解析失败`, "error"); }
    }
    const fd = new FormData();
    if (events.length) fd.append("events", new Blob([JSON.stringify(events)], { type: "application/json" }), "events.json");
    if (probes.length) fd.append("probes", new Blob([JSON.stringify(probes)], { type: "application/json" }), "probes.json");
    if (logs.length) fd.append("logs", new Blob([JSON.stringify(logs)], { type: "application/json" }), "logs.json");
    if (!events.length && !probes.length && !logs.length) { toast("未从拖入文件识别到事件、探测或配对日志", "error"); return; }
    try {
      const resp = await api("/api/workspace/upload", { method: "POST", body: fd });
      state.history = [];
      applyWorkspace(resp);
      toast("拖拽数据已建立复盘", "ok");
      await runCheck();
    } catch (e) { toast("拖拽上传失败：" + e.message, "error"); }
  });
}

async function init() {
  bindEvents();
  try {
    const h = await api("/api/health");
    const chip = $("#apiHealth");
    chip.className = "chip chip-ok";
    chip.innerHTML = `<span class="dot"></span>后端已连接 · ${esc(h.service)}`;
  } catch (_) {
    const chip = $("#apiHealth");
    chip.className = "chip chip-err";
    chip.textContent = "后端不可用";
  }
  // 尝试恢复本会话工作区（cookie 会话）。
  try {
    const resp = await api("/api/state");
    if (resp.workspace) applyWorkspace(resp);
  } catch (_) { /* 首次访问无工作区 */ }
}

document.addEventListener("DOMContentLoaded", init);
