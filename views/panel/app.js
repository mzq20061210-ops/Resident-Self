// 她的心 · 后台面板。没有第三方库：心电线、图谱、日历都是自己画的，离线也能用。
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const $ = (id) => document.getElementById(id);
const tok = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim() || "#999";
const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const S = { owner: "", me: "她", you: "他", sseId: null, pollTimer: null, heart: null };

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = String(text);
  return e;
}
function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
function tone(v) { return v === null || v === undefined ? "" : v > 0.15 ? "warm" : v < -0.15 ? "cool" : ""; }
// 情绪名 → 冷暖（跟 heart.py 的效价表一致，只用来上色）
const WARM = new Set(["开心", "心动", "害羞", "安心", "感动", "期待", "黏", "傲娇"]);
const COOL = new Set(["吃醋", "心疼", "失落", "委屈", "不安", "生气"]);
function emoTone(e) { return WARM.has(e) || (e && e.startsWith("想")) ? "warm" : COOL.has(e) ? "cool" : ""; }
function setConn(state, text) { const c = $("conn"); c.dataset.state = state; c.textContent = text; }

// ─────────────────────────────── 心电线：跳得多快 = 多激动，起伏多大 = 多强烈，颜色 = 冷暖
const ECG = { period: 1.0, amp: 0.25, color: "", hist: [], last: 0, phase: 0, running: false };

function beat(x) {
  const g = (m, s, a) => a * Math.exp(-((x - m) ** 2) / (2 * s * s));
  return g(0.16, 0.028, 0.10) - g(0.29, 0.008, 0.16) + g(0.32, 0.011, 1.0) - g(0.35, 0.010, 0.30) + g(0.56, 0.05, 0.22);
}

function ecgFrom(h) {
  const top = (h.top && h.top[0]) ? h.top[0].v : 0;
  const a = typeof h.arousal === "number" ? h.arousal : 0.2;
  ECG.period = 60 / (56 + 74 * Math.max(0, Math.min(1, a)));
  ECG.amp = 0.16 + 0.72 * Math.min(1, top);
  const t = tone(h.valence);
  ECG.color = t === "warm" ? tok("--page-rose") : t === "cool" ? tok("--page-slate") : tok("--page-mute");
}

function ecgSize(cv) {
  const r = cv.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.round(r.width * dpr)), hgt = Math.max(1, Math.round(r.height * dpr));
  if (cv.width !== w || cv.height !== hgt) { cv.width = w; cv.height = hgt; }
  return { w, h: hgt, dpr };
}

function ecgFrame(now) {
  const cv = $("ecg");
  const { w, h, dpr } = ecgSize(cv);
  const ctx = cv.getContext("2d");
  const dt = ECG.last ? Math.min(0.1, (now - ECG.last) / 1000) : 0;
  ECG.last = now;
  ECG.phase = (ECG.phase + dt / ECG.period) % 1;
  // 每帧推进的像素数固定：4 秒走完一屏
  const step = Math.max(1, Math.round((w / 4) * dt));
  const adv = dt / ECG.period, start = ECG.phase - adv + 1;
  for (let i = 1; i <= step; i++) ECG.hist.push(beat((start + (i / step) * adv) % 1) * ECG.amp);
  if (ECG.hist.length > w) ECG.hist.splice(0, ECG.hist.length - w);
  ctx.clearRect(0, 0, w, h);
  ctx.strokeStyle = tok("--page-line"); ctx.lineWidth = 1 * dpr;
  ctx.beginPath(); ctx.moveTo(0, h * 0.62); ctx.lineTo(w, h * 0.62); ctx.stroke();
  ctx.lineWidth = 2 * dpr; ctx.lineJoin = "round"; ctx.strokeStyle = ECG.color || tok("--page-mute");
  ctx.beginPath();
  const off = w - ECG.hist.length;
  ECG.hist.forEach((v, i) => { const x = off + i, y = h * 0.62 - v * h * 0.55; i ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
  ctx.stroke();
  // 左边淡出
  const fade = ctx.createLinearGradient(0, 0, w * 0.25, 0);
  fade.addColorStop(0, tok("--page-bg")); fade.addColorStop(1, "rgba(0,0,0,0)");
  ctx.globalCompositeOperation = "destination-out";
  ctx.fillStyle = fade; ctx.fillRect(0, 0, w * 0.25, h);
  ctx.globalCompositeOperation = "source-over";
  if (ECG.hist.length) {
    const y = h * 0.62 - ECG.hist[ECG.hist.length - 1] * h * 0.55;
    ctx.fillStyle = ECG.color || tok("--page-mute");
    ctx.beginPath(); ctx.arc(w - 2 * dpr, y, 3.5 * dpr, 0, Math.PI * 2); ctx.fill();
  }
}

function ecgStatic() {
  const cv = $("ecg"); const { w, h, dpr } = ecgSize(cv); const ctx = cv.getContext("2d");
  ctx.clearRect(0, 0, w, h); ctx.lineWidth = 2 * dpr; ctx.strokeStyle = ECG.color || tok("--page-mute");
  ctx.beginPath();
  for (let x = 0; x < w; x++) {
    const t = (x / w) * 4 / ECG.period; const y = h * 0.62 - beat(t % 1) * ECG.amp * h * 0.55;
    x ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
  }
  ctx.stroke();
}

function ecgLoop(now) {
  if (!document.hidden) ecgFrame(now); else ECG.last = 0;
  requestAnimationFrame(ecgLoop);
}

// ─────────────────────────────── 她现在
function renderHeart(h) {
  if (!h) return;
  S.heart = h; S.me = h.me || S.me; S.you = h.you || S.you;
  $("h-kicker").textContent = `${S.me}现在` + (h.temperament ? ` · ${h.temperament}的性子` : "");
  const emo = $("h-emo");
  if (!h.enabled) {
    emo.textContent = "心情没开"; emo.dataset.tone = "";
    $("h-second").textContent = "插件配置里打开 heart_enabled 就有了。";
  } else {
    emo.textContent = h.headline || "很平静";
    emo.dataset.tone = tone(h.valence);
    $("h-second").textContent = h.second || "";
  }
  const cause = $("h-cause"); clear(cause);
  if (h.cause) { cause.append("因为 "); cause.append(el("b", "", h.cause)); }
  else if (h.empty) cause.textContent = `还没跟${S.you}说过话。`;
  const bars = $("bars"); clear(bars);
  (h.top || []).forEach(({ e, v }) => {
    const row = el("div", "bar-row");
    row.append(el("span", "name", e));
    const tr = el("div", "bar-track"); const f = el("div", "bar-fill " + emoTone(e));
    tr.append(f); row.append(tr); row.append(el("span", "num", v.toFixed(2)));
    bars.append(row);
    requestAnimationFrame(() => { f.style.width = Math.round(Math.min(1, v) * 100) + "%"; });
  });
  // v5.2：心境、关系、危机
  const ex = $("h-extra"); clear(ex);
  if (h.crisis) ex.append(el("p", "crisis", `刚才${S.you}说的话里有危机信号，这几个小时${S.me}会先顾着${S.you}的安全。`));
  if (h.mood) ex.append(el("p", "", `这一阵：${h.mood}`));
  if (h.bond) {
    const b = el("div", "bond");
    [["亲近", h.bond.close], ["安全感", h.bond.secure]].forEach(([k, v]) => {
      const row = el("div", "bar-row");
      row.append(el("span", "name", k));
      const tr = el("div", "bar-track"); const f = el("div", "bar-fill"); f.style.width = Math.round(Math.min(1, v) * 100) + "%";
      tr.append(f); row.append(tr); row.append(el("span", "num", Number(v).toFixed(2)));
      b.append(row);
    });
    ex.append(b);
  }
  ecgFrom(h);
  if (reduceMotion) ecgStatic();
  renderCauses(h.causes || []);
}

function renderCauses(cs) {
  const ol = $("causes"); clear(ol);
  $("why-title").textContent = cs.length ? `最近让${S.me}心里动了一下的 ${cs.length} 件事` : `让${S.me}心里动了一下的`;
  if (!cs.length) { ol.append(el("li", "empty", "还没有。")); return; }
  cs.forEach((c) => {
    const li = el("li");
    const meta = el("div", "meta");
    meta.append(el("span", "emo " + emoTone(c.e), c.e)); meta.append(el("span", "", c.t));
    li.append(meta); li.append(el("div", "text", c.why));
    ol.append(li);
  });
}

// ─────────────────────────────── 两周 + 24 小时
function renderCalendar(days) {
  const box = $("cal"); clear(box);
  let warm = 0, cool = 0;
  days.forEach((d) => {
    const cell = el("div");
    const sq = el("div", "d");
    if (d.v !== null && d.v !== undefined) {
      const t = tone(d.v); const a = 0.25 + Math.min(1, Math.abs(d.v)) * 0.75;
      sq.style.background = t === "cool" ? tok("--page-slate") : t === "warm" ? tok("--page-rose") : tok("--page-mute");
      sq.style.opacity = String(t ? a : 0.5);
      if (t === "warm") warm++; else if (t === "cool") cool++;
    }
    sq.title = `${d.day}${d.e ? " · " + d.e : " · 没记"}`;
    cell.append(sq); cell.append(el("div", "lab", d.day.slice(3)));
    box.append(cell);
  });
  const any = days.some((d) => d.v !== null && d.v !== undefined);
  $("cal-title").textContent = any ? `这两周 ${warm} 天偏暖、${cool} 天偏低` : "这两周还没有心情记录";
}

function renderCurve(points) {
  const svg = $("curve"); clear(svg);
  const NS = "http://www.w3.org/2000/svg";
  const mid = 45;
  const base = document.createElementNS(NS, "line");
  base.setAttribute("x1", "0"); base.setAttribute("x2", "600"); base.setAttribute("y1", mid); base.setAttribute("y2", mid);
  base.setAttribute("stroke", tok("--page-line")); base.setAttribute("stroke-width", "1");
  svg.append(base);
  const now = Date.now() / 1000;
  if (!points.length) { $("curve-cap").textContent = "这 24 小时没有明显的心情起伏。"; return; }
  points.forEach((p) => {
    const x = 600 * (1 - (now - p.ts) / 86400);
    const y = mid - p.v * 38;
    const c = document.createElementNS(NS, "circle");
    c.setAttribute("cx", x.toFixed(1)); c.setAttribute("cy", y.toFixed(1));
    c.setAttribute("r", (2 + p.i * 3).toFixed(1));
    c.setAttribute("fill", p.v > 0.15 ? tok("--page-rose") : p.v < -0.15 ? tok("--page-slate") : tok("--page-mute"));
    c.setAttribute("opacity", "0.8");
    const t = document.createElementNS(NS, "title");
    t.textContent = `${new Date(p.ts * 1000).toTimeString().slice(0, 5)} ${p.e}`;
    c.append(t); svg.append(c);
  });
  const hi = points.reduce((a, b) => (b.v > a.v ? b : a)), lo = points.reduce((a, b) => (b.v < a.v ? b : a));
  const hm = (p) => new Date(p.ts * 1000).toTimeString().slice(0, 5);
  $("curve-cap").textContent = `这 24 小时：最暖是 ${hm(hi)} 的${hi.e}` + (lo.v < -0.15 ? `，最低是 ${hm(lo)} 的${lo.e}` : "") + "。越靠右越近。";
}

function renderMemory(ov) {
  const st = ov.stats || {};
  $("mem-title").textContent = st.total ? `${S.me}记得 ${st.total} 件事，这是最近记下的` : "还没有记忆";
  const ul = $("recent"); clear(ul);
  (ov.recent || []).forEach((r) => {
    const li = el("li"); li.append(el("span", "t", r.text)); li.append(el("span", "m", `${r.kind} · ${r.ago}`));
    ul.append(li);
  });
  if (!(ov.recent || []).length) ul.append(el("li", "empty", "多聊几句，或者用 /记忆 记 写一条。"));
  const pr = $("promises"); clear(pr);
  if ((ov.promises || []).length) {
    pr.append(el("h4", "", `还没兑现的约定 ${ov.promises.length} 个`));
    ov.promises.forEach((p) => pr.append(el("p", "", p.text + (p.due ? `（${p.due}）` : ""))));
  }
  const rf = $("reflect"); clear(rf);
  if ((ov.reflections || []).length) {
    rf.append(el("h4", "", `${S.me}对${S.you}的认识`));
    ov.reflections.forEach((t) => rf.append(el("p", "", t)));
  }
}

function renderFoot(rt) {
  if (!rt) return;
  const bits = [rt.version, `${rt.level}档`];
  if (rt.via) bits.push(rt.via === "临时消息" ? "心情和记忆放在本轮临时消息里" : "心情和记忆放在系统提示里");
  if (rt.perf && rt.perf.n) bits.push(`最近 ${rt.perf.n} 轮注入中位 ${rt.perf.mid}ms`);
  if (rt.level === "完整") bits.push(`今天模型 ${rt.calls.chat}/${rt.calls.chat_cap || "不限"} 次`);
  if (rt.proactive_on) bits.push(`今天主动找了 ${rt.proactive_today} 次`);
  if (rt.queued > 50) bits.push(`后台排队 ${rt.queued}`);
  const foot = $("foot"); clear(foot);
  foot.append(document.createTextNode(bits.join(" · ") + " · "));
  // v5.5：运行状况。有问题时显眼一点，点开看出在哪一行
  const b = el("button", "diag-btn" + (rt.problems ? " warn" : ""), rt.problems ? `最近有 ${rt.problems} 种问题` : "运行状况");
  b.type = "button"; b.setAttribute("aria-expanded", "false"); b.setAttribute("aria-controls", "diag");
  b.onclick = () => toggleDiag(b);
  foot.append(b);
}

async function toggleDiag(btn) {
  const box = $("diag");
  if (!box.hidden) { box.hidden = true; btn.setAttribute("aria-expanded", "false"); return; }
  box.hidden = false; btn.setAttribute("aria-expanded", "true"); clear(box); box.append(el("p", "muted", "查一下…"));
  try {
    const d = await bridge.apiGet("diag");
    clear(box);
    box.append(el("h3", "", `运行状况 · ${d.version}`));
    const ul = el("ul", "diag-list");
    (d.checks || []).forEach((c) => { const li = el("li", "chk " + (c.mark === "✓" ? "ok" : c.mark === "✗" ? "bad" : "warn"));
      li.append(el("b", "", c.name), document.createTextNode("：" + c.detail)); ul.append(li); });
    if (d.by) ul.append(el("li", "chk ok", "今天模型花在：" + d.by));
    box.append(ul);
    box.append(el("h4", "", d.problems.length ? `最近 3 天的问题（${d.problems.length} 种）` : "最近 3 天没有问题"));
    const pl = el("ul", "diag-list");
    (d.problems || []).forEach((p) => {
      const li = el("li", "prob " + p.level);
      li.append(el("div", "", `${p.ago} · ${p.n} 次 · ${p.msg}`), el("code", "", p.where));
      pl.append(li);
    });
    box.append(pl);
    box.append(el("p", "muted small", "要请别人帮你看：在聊天里发 /自检 导出，把生成的文件发过去（不含 key 和记忆内容）。"));
  } catch (err) {
    clear(box); box.append(el("p", "muted", "读不到：" + (err && err.message ? err.message : err)));
  }
}

// ─────────────────────────────── 图谱（v5.3：graph.js 里的动态图谱）
let GV = null;

function fmtDay(ts) {
  const d = new Date(ts * 1000), now = new Date();
  return (d.getFullYear() !== now.getFullYear() ? d.getFullYear() + "年" : "") + (d.getMonth() + 1) + "月" + d.getDate() + "日";
}

function showTime(t) {
  const r = GV && GV.range();
  $("g-date").textContent = t === null || t === undefined ? "现在" : fmtDay(t);
  if (r && t !== null && t !== undefined) $("g-slider").value = String(Math.round(1000 * (t - r.min) / Math.max(1, r.max - r.min)));
  else $("g-slider").value = "1000";
  $("g-play").textContent = GV && GV.playing() ? "⏸ 停" : "▶ 回放";
  $("g-play").setAttribute("aria-pressed", GV && GV.playing() ? "true" : "false");
}

function renderLegend() {
  const box = $("g-legend"); clear(box);
  if (!GV) return;
  GV.legend().forEach(({ color, label }) => {
    const it = el("span", "lg"); const dot = el("i"); dot.style.background = color;
    it.append(dot, document.createTextNode(label)); box.append(it);
  });
}

function setGraph(g, refresh) {
  const empty = !(g.nodes || []).length;
  $("g-empty").hidden = !empty;
  if (!GV) return;
  GV.setYou(g.you || S.you);
  if (!refresh) { GV.stop(false); GV.setTime(null); }
  GV.setData(g);
  renderLegend();
  if (!refresh) showTime(null);
  const r = g.range;
  $("g-slider").disabled = !r; $("g-play").disabled = !r;
  S.graph = g;
  drawSpark(g);
  countLine();
}

function countLine() {
  if (!GV) return;
  const empty = !(S.graph && (S.graph.nodes || []).length);
  const c = GV.counts();
  $("g-count").textContent = empty ? "" : `${c.nodes} 个人和物 · ${c.edges} 条关系` + (c.fresh ? ` · 今天新认识 ${c.fresh} 个` : "")
    + (c.lit ? ` · ${S.me}刚想起 ${c.lit} 个` : "") + (c.hidden ? ` · 提得少的 ${c.hidden} 个先收起来了` : "");
}

// v5.9 时间轴上的密度（G6 的 timebar）：哪段时间提到的人和关系多，滑块下面就高一点
function drawSpark(g) {
  const cv = $("g-spark"); if (!cv) return;
  const r = cv.getBoundingClientRect(); const dpr = window.devicePixelRatio || 1;
  cv.width = Math.max(1, Math.round(r.width * dpr)); cv.height = Math.max(1, Math.round(r.height * dpr));
  const ctx = cv.getContext("2d"); ctx.clearRect(0, 0, cv.width, cv.height);
  const rg = g && g.range; if (!rg || rg.max <= rg.min) return;
  const N = 60, bins = new Array(N).fill(0);
  const put = (ts) => { if (!ts) return; const i = Math.min(N - 1, Math.max(0, Math.floor((ts - rg.min) / (rg.max - rg.min) * N))); bins[i]++; };
  (g.nodes || []).forEach((n) => { if (!n.self) put(n.first); });
  (g.edges || []).forEach((e) => { put(e.from); if (e.to) put(e.to); });
  const mx = Math.max(1, ...bins), bw = cv.width / N;
  ctx.fillStyle = tok("--page-rose"); ctx.globalAlpha = 0.35;
  bins.forEach((v, i) => { if (!v) return; const hgt = Math.max(2 * dpr, (v / mx) * cv.height); ctx.fillRect(i * bw + 0.5, cv.height - hgt, Math.max(1, bw - 1.5), hgt); });
  ctx.globalAlpha = 1;
}

async function refreshGraph() {
  if (!GV || document.hidden || GV.playing() || !S.owner) return;
  try {
    const owner = S.owner;
    const g = await bridge.apiGet("graph", { owner });
    if (owner === S.owner && !GV.playing()) setGraph(g, true);
  } catch (_) { /* 下次再刷 */ }
}

function initGraph() {
  if (!window.SBGraph) { $("g-sub").textContent = "图谱脚本没加载上（graph.js）。"; return; }
  GV = window.SBGraph.create($("graph"), {
    tok, reduceMotion,
    onPick: (name) => { if (name) loadEntity(name); else { clear($("detail")); $("detail").append(el("p", "muted", `点一个名字，看${S.me}记得的跟它有关的事。`)); } },
    onTime: (t) => showTime(t),
  });
  const find = () => {
    const name = GV.find($("g-find").value);
    $("g-find").setAttribute("aria-invalid", name || !$("g-find").value.trim() ? "false" : "true");
    if (name) { GV.focus(name); loadEntity(name); }
  };
  $("g-find").addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); find(); } });
  $("g-find").addEventListener("change", find);
  document.querySelectorAll("#g-mode button").forEach((b) => b.addEventListener("click", () => {
    document.querySelectorAll("#g-mode button").forEach((x) => x.setAttribute("aria-pressed", x === b ? "true" : "false"));
    GV.setMode(b.dataset.mode); renderLegend();
  }));
  document.querySelectorAll("#g-local button").forEach((b) => b.addEventListener("click", () => {
    document.querySelectorAll("#g-local button").forEach((x) => x.setAttribute("aria-pressed", x === b ? "true" : "false"));
    GV.setLocal(+b.dataset.d);
    if (+b.dataset.d && !GV.selected()) { const d = $("detail"); clear(d); d.append(el("p", "muted", "先点一个名字，就只看它周边。")); }
  }));
  $("g-past").addEventListener("change", () => GV.setShowPast($("g-past").checked));
  // v5.15.1.4 只看提到几次以上的（人和物多了以后不糊成一团）
  document.querySelectorAll("#g-min button").forEach((b) => b.addEventListener("click", () => {
    document.querySelectorAll("#g-min button").forEach((x) => x.setAttribute("aria-pressed", x === b ? "true" : "false"));
    GV.setMinN(+b.dataset.n); countLine();
  }));
  window.addEventListener("resize", () => { if (S.graph) drawSpark(S.graph); });
  // 图谱每 20 秒悄悄刷一次（v5.15.1.4 以前 90 秒）：新认识的人和物会从邻居身边长出来，她刚想起的会亮；
  // 页面切到后台时不刷（refreshGraph 里看 document.hidden）
  setInterval(refreshGraph, 20000);
  $("g-in").addEventListener("click", () => GV.zoom(1.3));
  $("g-out").addEventListener("click", () => GV.zoom(1 / 1.3));
  $("g-fit").addEventListener("click", () => GV.fit());
  $("g-slider").addEventListener("input", () => {
    const r = GV.range(); if (!r) return;
    GV.stop(false);
    const v = +$("g-slider").value;
    const t = v >= 1000 ? null : r.min + (r.max - r.min) * v / 1000;
    GV.setTime(t); showTime(t);
  });
  $("g-play").addEventListener("click", () => {
    if (GV.playing()) { GV.stop(true); showTime(null); return; }
    GV.play(14); showTime(GV.range() ? GV.range().min : null);
  });
}

async function loadEntity(name) {
  const box = $("detail"); clear(box); box.append(el("p", "muted", "翻一下…"));
  try {
    const d = await bridge.apiGet("entity", { owner: S.owner, name });
    clear(box);
    box.append(el("h3", "", d.name));
    if (d.aliases && d.aliases.length) box.append(el("div", "aka", "也叫 " + d.aliases.join("、")));
    if (d.relations && d.relations.length) {
      box.append(el("h4", "", "关系"));
      const ul = el("ul"); d.relations.forEach((r) => ul.append(el("li", "rel" + (r.past ? " past" : ""), `${r.s} ${r.rel} ${r.t}`)));
      box.append(ul);
    }
    box.append(el("h4", "", d.memories.length ? `${S.me}记得的 ${d.memories.length} 件事` : "还没有直接提到它的记忆"));
    const ul = el("ul");
    d.memories.forEach((m) => { const li = el("li", "", m.text); li.append(el("span", "ago", m.ago)); ul.append(li); });
    box.append(ul);
    if (d.moods && d.moods.length) box.append(el("p", "muted small", "提起时的心情：" + d.moods.map(([e, n]) => `${e}×${n}`).join("、")));
  } catch (err) {
    clear(box); box.append(el("p", "muted", "读不到：" + (err && err.message ? err.message : err)));
  }
}

// ─────────────────────────────── v5.1 试一句话
async function runProbe(ev) {
  if (ev) ev.preventDefault();
  const q = $("probe-q").value.trim(), ctx = $("probe-ctx").value.trim();
  const box = $("probe-out"); clear(box);
  if (!q) { box.append(el("p", "muted", "先输入一句话。")); return; }
  box.append(el("p", "muted", "想一下…"));
  try {
    const d = await bridge.apiGet("recall", { owner: S.owner, q, ctx });
    clear(box);
    const head = el("p", "muted small",
      `门槛 ${Number(d.threshold || 0).toFixed(2)} · 最多 ${d.limit} 条 · ` + (d.vector ? "用了向量" : "没用向量（基础档或没有 key）") +
      (d.expanded ? ` · 别名换成了「${d.expanded}」` : "") + (d.context_used ? " · 带上了前一句" : ""));
    box.append(head);
    if (!d.hits.length) box.append(el("p", "probe-none", `这句她什么都不会想起：没有一条够相关。闲聊时这是对的，宁可少说也不硬提一件不相干的事。`));
    const list = el("ol", "probe-list");
    d.hits.forEach((h) => list.append(probeItem(h)));
    box.append(list);
    if (d.below && d.below.length) {
      const det = el("details", "probe-below");
      det.append(el("summary", "", `差一点的 ${d.below.length} 条`));
      const ul = el("ul", "probe-list dim");
      d.below.forEach((h) => ul.append(probeItem(h)));
      det.append(ul); box.append(det);
    }
  } catch (err) {
    clear(box); box.append(el("p", "muted", "读不到：" + (err && err.message ? err.message : err)));
  }
}

function probeItem(h) {
  const li = el("li", "probe-item" + (h.passed ? "" : " dim"));
  const top = el("div", "probe-text", h.text);
  top.append(el("span", "tag", h.kind));
  if (h.rel !== undefined && h.rel !== null) top.append(el("span", "tag num", "相关 " + Number(h.rel).toFixed(2)));
  li.append(top);
  const why = el("ul", "why-list");
  (h.why || []).forEach((w) => why.append(el("li", "", w)));
  li.append(why);
  return li;
}

// ─────────────────────────────── v5.1 记忆库
const LIB = { page: 1, q: "", trash: false };

async function loadLib(page) {
  LIB.page = page || 1;
  const list = $("lib-list"); clear(list); list.append(el("li", "muted", "翻一下…"));
  try {
    const d = await bridge.apiGet("memories", { owner: S.owner, q: LIB.trash ? "" : LIB.q, page: LIB.page, trash: LIB.trash ? "1" : "" });
    clear(list);
    if (!d.items.length) list.append(el("li", "muted", LIB.trash ? "回收站是空的。" : LIB.q ? "没搜到。" : "还没有记忆。"));
    d.items.forEach((m) => list.append(libItem(m)));
    const pg = $("lib-pager"); clear(pg);
    if (d.pages > 1) {
      const prev = el("button", "", "上一页"); prev.disabled = d.page <= 1; prev.onclick = () => loadLib(d.page - 1);
      const next = el("button", "", "下一页"); next.disabled = d.page >= d.pages; next.onclick = () => loadLib(d.page + 1);
      pg.append(prev, el("span", "muted small num", `${d.page} / ${d.pages} · 共 ${d.total} 条`), next);
    } else if (d.total) pg.append(el("span", "muted small", `共 ${d.total} 条`));
  } catch (err) {
    clear(list); list.append(el("li", "muted", "读不到：" + (err && err.message ? err.message : err)));
  }
}

function libItem(m) {
  const li = el("li", "lib-item" + (m.hidden ? " dim" : ""));
  li.dataset.id = m.id;
  const body = el("div", "lib-body");
  const txt = el("div", "lib-text", m.text);
  body.append(txt);
  const meta = el("div", "lib-meta muted small");
  meta.append(el("span", "num", "#" + m.id), el("span", "", m.kind), el("span", "", m.phase), el("span", "", m.ago));
  if (m.conf) meta.append(el("span", "", m.conf));
  if (m.pinned) meta.append(el("span", "flag", "置顶"));
  if (m.locked) meta.append(el("span", "flag", "锁"));
  if (m.hidden) meta.append(el("span", "flag", "藏起来了"));
  body.append(meta);
  if (m.quote) body.append(el("div", "lib-quote muted small", "原话：「" + m.quote + "」"));
  li.append(body);
  const acts = el("div", "lib-acts");
  const btn = (label, fn, cls) => { const b = el("button", cls || "", label); b.type = "button"; b.onclick = fn; acts.append(b); return b; };
  if (m.deleted) { btn("恢复", () => act(m.id, "restore")); li.append(acts); return li; }
  if (!m.locked) btn("改", () => startEdit(li, m));
  btn(m.hidden ? "不藏" : "藏", () => act(m.id, m.hidden ? "show" : "hide"));
  btn(m.locked ? "解锁" : "锁", () => act(m.id, m.locked ? "unlock" : "lock"));
  btn(m.pinned ? "取消置顶" : "置顶", () => act(m.id, m.pinned ? "unpin" : "pin"));
  if (!m.locked) btn("删", () => { if (window.confirm(`删掉 #${m.id}？之后能在回收站找回。`)) act(m.id, "delete"); }, "danger");
  li.append(acts);
  return li;
}

function startEdit(li, m) {
  const body = li.querySelector(".lib-body"); clear(body);
  const ta = el("textarea", "lib-edit"); ta.value = m.text; ta.maxLength = 200; ta.rows = 2; ta.setAttribute("aria-label", "新说法");
  const row = el("div", "lib-acts");
  const save = el("button", "", "保存"); save.type = "button";
  const cancel = el("button", "", "取消"); cancel.type = "button";
  save.onclick = () => act(m.id, "edit", ta.value);
  cancel.onclick = () => loadLib(LIB.page);
  row.append(save, cancel);
  body.append(ta, row);
  ta.focus();
}

async function act(id, action, text) {
  const msg = $("lib-msg");
  msg.textContent = "…";
  try {
    if (!bridge.apiPost) { msg.textContent = "这个版本的 AstrBot 不支持在面板里改，用聊天指令 /记忆 改 / 删 / 隐藏 / 锁"; return; }
    const r = await bridge.apiPost("memory_edit", { owner: S.owner, id, action, text: text || "" });
    msg.textContent = (r.ok ? `#${id} ` : "") + (r.message || "");
    if (r.ok) loadLib(LIB.page);
  } catch (err) {
    msg.textContent = "没改成：" + (err && err.message ? err.message : err);
  }
}

// ─────────────────────────────── v5.9 她的设定和日子（面板上看、改）
const HER = { tab: "about", data: null };

function herMsg(t) { $("her-msg").textContent = t || ""; }

async function loadHer() {
  if (!S.owner && S.owner !== "") return;
  const box = $("her-body");
  try {
    HER.data = await bridge.apiGet("extras", { owner: S.owner });
    renderHer();
  } catch (err) {
    clear(box); box.append(el("p", "muted", "读不到：" + (err && err.message ? err.message : err) + "（AstrBot 或插件版本太老？）"));
  }
}

async function herEdit(body, reload) {
  if (!bridge.apiPost) { herMsg("这个版本的 AstrBot 不支持在面板里改，用聊天指令。"); return null; }
  herMsg("…");
  try {
    const r = await bridge.apiPost("extras_edit", Object.assign({ owner: S.owner }, body));
    herMsg(r.message || (r.ok ? "好了" : "没改成"));
    if (r.ok && reload !== false) await loadHer();
    return r;
  } catch (err) { herMsg("没改成：" + (err && err.message ? err.message : err)); return null; }
}

function btn(label, fn, cls) { const b = el("button", "mini" + (cls ? " " + cls : ""), label); b.type = "button"; b.onclick = fn; return b; }
function field(ph, val, max, cls) { const i = el("input", cls || ""); i.type = "text"; i.placeholder = ph; i.value = val || ""; if (max) i.maxLength = max; i.setAttribute("aria-label", ph); return i; }
function note(t) { return el("p", "muted small her-note", t); }

function renderHer() {
  document.querySelectorAll(".tabs [role=tab]").forEach((b) => b.setAttribute("aria-selected", b.dataset.tab === HER.tab ? "true" : "false"));
  const box = $("her-body"); clear(box);
  const d = HER.data; if (!d) return;
  ({ about: herAbout, self: herSelf, lore: herLore, days: herDays, promise: herPromise, life: herLife })[HER.tab](box, d);
}

function herAbout(box, d) {
  const a = d.about || {};
  box.append(note(`${d.me}每轮都带着的「关于${d.you}」：不看这句话说什么，闲聊时也在。从事实、偏好、习惯、底线里挑本身最要紧、最常被想起的，加上这几天的事和一条体会。` + (a.enabled ? "" : "（配置里 about_enabled 关着，现在不放）")));
  const list = el("ul", "her-list");
  (a.facts || []).forEach((f) => {
    const li = el("li", "her-item");
    const t = el("div", "her-text", f.text); t.append(el("span", "tag", f.kind)); li.append(t);
    const acts = el("div", "her-acts");
    acts.append(btn("一定要在", () => herEdit({ kind: "about", action: "boost", id: f.id })),
      btn("藏起来", () => { if (window.confirm(`藏起 #${f.id}？不会再被想起，记忆库里能取消。`)) herEdit({ kind: "about", action: "hide", id: f.id }); }));
    li.append(acts); list.append(li);
  });
  if (!(a.facts || []).length) list.append(el("li", "muted", `还没有。多聊几句会自动整理（完整档），或者 /记忆 记 实 ${d.you}在杭州上班`));
  box.append(el("h4", "", "要点"), list);
  if ((a.events || []).length) {
    const ul = el("ul", "her-list");
    a.events.forEach((e) => { const li = el("li", "her-item"); const t = el("div", "her-text", e.text); t.append(el("span", "tag", e.ago)); li.append(t);
      li.append(el("div", "her-acts")); li.lastChild.append(btn("藏起来", () => herEdit({ kind: "about", action: "hide", id: e.id }))); ul.append(li); });
    box.append(el("h4", "", `${d.you}这几天`), ul, note(`${d.me}会顺口问一句后来怎么样。`));
  }
  if (a.insight) box.append(el("h4", "", "体会"), el("p", "her-insight", a.insight.text));
}

function herSelf(box, d) {
  const s = d.self_facts || {};
  box.append(note(`${d.me}自己随口说过的、关于她自己的事。以后聊到相关的会提醒她前后对得上；说了相反的就当她变了。self.md 写了的不重复记。` + (s.enabled ? "" : "（配置里 self_facts 关着）")));
  const form = el("form", "her-form");
  const inp = field("替她记一句：我怕打雷 · 我老家在苏州 · 我是双子座", "", 40);
  form.append(inp, (() => { const b = el("button", "primary", "记下"); b.type = "submit"; return b; })());
  form.onsubmit = (ev) => { ev.preventDefault(); if (inp.value.trim()) herEdit({ kind: "self", action: "add", text: inp.value.trim() }); };
  box.append(form);
  const by = {};
  (s.items || []).forEach((x) => { (by[x.cat] = by[x.cat] || []).push(x); });
  const cats = Object.keys(by);
  if (!cats.length) box.append(el("p", "muted", "还没有。"));
  cats.forEach((k) => {
    box.append(el("h4", "", k));
    const ul = el("ul", "her-list");
    by[k].forEach((x) => {
      const li = el("li", "her-item");
      const t = el("div", "her-text", x.text);
      if (x.n > 1) t.append(el("span", "tag", `说过 ${x.n} 次`));
      t.append(el("span", "tag", x.ago));
      if (x.was) t.append(el("span", "tag was", `以前说「${x.was}」`));
      li.append(t);
      const acts = el("div", "her-acts"); acts.append(btn("删", () => herEdit({ kind: "self", action: "delete", id: x.id }), "danger")); li.append(acts);
      ul.append(li);
    });
    box.append(ul);
  });
}

function loreForm(e, onDone) {
  const f = el("form", "lore-form");
  const keys = field("关键词，用逗号隔开：小橘,橘子", (e && e.keys || []).join(","), 200);
  const content = el("textarea", ""); content.rows = 3; content.maxLength = 2000; content.placeholder = "内容：{{user}} 养的橘猫，三岁，怕吹风机（{{char}} = 她，{{user}} = 他）";
  content.value = e ? e.content : ""; content.setAttribute("aria-label", "内容");
  const row = el("div", "lore-row");
  const cst = el("label", "chk"); const cb = el("input"); cb.type = "checkbox"; cb.checked = !!(e && e.constant); cst.append(cb, document.createTextNode(" 常驻（不看关键词，一直在）"));
  const sec = field("第二组关键词（可不填）", (e && e.secondary || []).join(","), 200, "sec");
  const logic = el("select"); ["任一", "全部", "都没有", "不全有"].forEach((k) => { const o = el("option", "", k); o.value = k; logic.append(o); });
  logic.value = (e && e.logic) || "任一"; logic.setAttribute("aria-label", "第二组怎么算");
  const pri = el("input", "num"); pri.type = "number"; pri.min = "0"; pri.max = "100"; pri.value = String(e ? e.priority : 10); pri.title = "预算不够时，数字小的先丢"; pri.setAttribute("aria-label", "优先级");
  row.append(cst, el("span", "muted small", "第二组："), logic, sec, el("span", "muted small", "优先级"), pri);
  const acts = el("div", "her-acts");
  const save = el("button", "primary", e ? "保存" : "加一条"); save.type = "submit";
  acts.append(save);
  if (onDone) acts.append(btn("取消", onDone));
  f.append(keys, content, row, acts);
  f.onsubmit = async (ev) => {
    ev.preventDefault();
    const split = (s) => s.split(/[,，、\n]+/).map((x) => x.trim()).filter(Boolean);
    await herEdit({ kind: "lore", action: e ? "update" : "add", id: e ? e.id : undefined, keys: split(keys.value), content: content.value,
      constant: cb.checked, secondary: split(sec.value), logic: logic.value, priority: +pri.value || 10 });
  };
  return f;
}

function herLore(box, d) {
  const L = d.lore || {};
  box.append(note(`聊到关键词时才放进这一轮的设定（世界观、身边的人和物、地点、梗），平时不占字数；常驻的放系统提示。每轮最多 ${L.budget} 字。` +
    (L.char ? ` {{char}} 现在换成「${L.char}」。` : "") + (L.enabled ? "" : "（配置里 lore_enabled 关着）")));
  if (L.error) box.append(el("p", "warn-line", L.error));
  // 试一句
  const tf = el("form", "her-form");
  const tq = field("试一句：小橘今天又不吃饭", "", 200);
  const tout = el("div", "muted small lore-test");
  tf.append(tq, (() => { const b = el("button", "", "试试"); b.type = "submit"; return b; })());
  tf.onsubmit = async (ev) => {
    ev.preventDefault(); if (!tq.value.trim()) return;
    const r = await herEdit({ kind: "lore", action: "test", q: tq.value.trim() }, false);
    if (!r) return;
    clear(tout);
    tout.textContent = r.hits.length ? "会放进：" + r.hits.map((h) => `#${h.id}（${h.why}）`).join("、") : "这句一条都不会触发。";
    if (r.const && r.const.length) tout.textContent += ` · 另外常驻 ${r.const.length} 条`;
    document.querySelectorAll(".lore-item").forEach((li) => li.classList.toggle("hit", r.hits.some((h) => String(h.id) === li.dataset.id)));
  };
  box.append(tf, tout);
  const addWrap = el("details", "lore-add"); addWrap.append(el("summary", "", "＋ 加一条设定"), loreForm(null));
  box.append(addWrap);
  const ul = el("ul", "her-list");
  (L.entries || []).forEach((e) => {
    const li = el("li", "her-item lore-item" + (e.enabled ? "" : " dim")); li.dataset.id = e.id;
    const body = el("div", "her-text-wrap");
    const head = el("div", "her-text");
    head.append(el("span", "num muted", "#" + e.id));
    if (e.constant) head.append(el("span", "tag strong", "常驻"));
    (e.keys || []).forEach((k) => head.append(el("span", "tag key", k)));
    if ((e.secondary || []).length) head.append(el("span", "tag", `${e.logic}：${e.secondary.join("/")}`));
    if (!e.enabled) head.append(el("span", "tag", "关着"));
    if (e.suspicious) head.append(el("span", "tag was", "像在下指令"));
    body.append(head, el("div", "lore-content", e.content));
    li.append(body);
    const acts = el("div", "her-acts");
    acts.append(btn("改", () => { clear(li); li.append(loreForm(e, () => renderHer())); }),
      btn(e.enabled ? "关" : "开", () => herEdit({ kind: "lore", action: e.enabled ? "disable" : "enable", id: e.id })),
      btn("删", () => { if (window.confirm(`删掉设定 #${e.id}？`)) herEdit({ kind: "lore", action: "delete", id: e.id }); }, "danger"));
    li.append(acts); ul.append(li);
  });
  if (!(L.entries || []).length) ul.append(el("li", "muted", "还是空的。有 SillyTavern 的世界书 / 角色卡：放进数据目录，聊天里发 /设定 导入 <文件名> 或 /角色卡 <文件名>。"));
  box.append(ul);
}

function herDays(box, d) {
  const D = d.days || {};
  box.append(note(`${D.today}${D.lunar ? `（农历${D.lunar}）` : ""}${D.met ? ` · 跟${d.you}认识第 ${D.met_n} 天` : ""}。提前几天${d.me}就记着，当天会说一声；公历农历都行。`));
  const form = el("form", "her-form");
  const inp = field("名字 日期：他生日 1998-03-14 · 在一起 2024-05-20 · 妈妈生日 农历腊月初九", "", 60);
  form.append(inp, (() => { const b = el("button", "primary", "记下"); b.type = "submit"; return b; })());
  form.onsubmit = (ev) => { ev.preventDefault(); if (inp.value.trim()) herEdit({ kind: "days", action: "add", text: inp.value.trim() }); };
  box.append(form);
  const ul = el("ul", "her-list");
  (D.items || []).forEach((x) => {
    const li = el("li", "her-item" + (x.in === 0 ? " today" : ""));
    const t = el("div", "her-text", x.name); t.append(el("span", "tag", x.label));
    t.append(el("span", "tag" + (x.in !== null && x.in <= 3 ? " strong" : ""), x.in === null ? "超出农历表的年份" : x.in === 0 ? "就是今天" : x.in === 1 ? "明天" : `还有 ${x.in} 天`));
    if (x.cal === "农历" && x.next) t.append(el("span", "tag", "今年 " + x.next.slice(5)));
    li.append(t);
    const acts = el("div", "her-acts"); acts.append(btn("删", () => herEdit({ kind: "days", action: "delete", id: x.id }), "danger")); li.append(acts);
    ul.append(li);
  });
  if (!(D.items || []).length) ul.append(el("li", "muted", "还没记。"));
  box.append(ul);
  const mf = el("form", "her-form small-form");
  const mi = field("认识的那天：2024-05-20", D.met || "", 20);
  mf.append(el("span", "muted small", "从哪天算认识："), mi, (() => { const b = el("button", "", "改"); b.type = "submit"; return b; })());
  mf.onsubmit = (ev) => { ev.preventDefault(); herEdit({ kind: "days", action: "met", date: mi.value.trim() }); };
  box.append(mf);
}

function herPromise(box, d) {
  box.append(note(`答应过${d.you}的事。写清时间（「明晚八点半」「周六下午」），快到的时候${d.me}会记着，开了主动找人还会先提醒。`));
  const form = el("form", "her-form");
  const t = field("答应了什么：陪他去看电影", "", 80);
  const due = field("什么时候（可不填）：明晚八点", "", 40, "due");
  form.append(t, due, (() => { const b = el("button", "primary", "记下"); b.type = "submit"; return b; })());
  form.onsubmit = (ev) => { ev.preventDefault(); if (t.value.trim()) herEdit({ kind: "promise", action: "add", text: t.value.trim(), due: due.value.trim() }); };
  box.append(form);
  const ul = el("ul", "her-list");
  (d.promises || []).forEach((p) => {
    const li = el("li", "her-item");
    const tx = el("div", "her-text", p.text); tx.append(el("span", "tag" + (p.late ? " was" : ""), p.say)); if (p.due) tx.append(el("span", "tag num", p.due));
    li.append(tx);
    const acts = el("div", "her-acts"); acts.append(btn("兑现了", () => herEdit({ kind: "promise", action: "done", id: p.id }))); li.append(acts);
    ul.append(li);
  });
  if (!(d.promises || []).length) ul.append(el("li", "muted", "没有没兑现的约定。"));
  box.append(ul);
}

// v5.10 她的一天：今天的作息（现在那段高亮）、她今天说过的、她这会儿会看到的；身份、换一份、自己写 life.md
function herLife(box, d) {
  const L = d.life || {};
  if (L.missing) { box.append(el("p", "muted", "插件版本太老，没有「她的一天」。")); return; }
  box.append(note(`${d.me}每天有一份作息，同一天怎么问「在干嘛」都对得上；她自己在回复里说过「我在追剧」「午饭吃了面」，会压过作息。` +
    `被问「在干嘛 / 吃了吗」时一定放进这一轮，平时预算紧了先让位。不调模型。` + (L.enabled ? "" : "（配置里 life_enabled 关着，现在不放）")));

  // 头：哪天、按什么排、换一份
  const head = el("div", "life-head");
  const kind = L.holiday ? "放假" : L.rest ? "周末" : "工作日";
  head.append(el("span", "life-day", `${L.day} · ${kind}`));
  const lab = el("label", "life-prof"); lab.append(document.createTextNode("身份 "));
  const sel = el("select"); sel.setAttribute("aria-label", "按什么身份排");
  (L.profiles || []).forEach((k) => { const o = el("option", "", k === "自动" ? `自动（猜的是${L.guess}）` : k); o.value = k; sel.append(o); });
  sel.value = L.profile || "自动";
  sel.disabled = !!L.has_file;
  sel.onchange = () => herEdit({ kind: "life", action: "profile", profile: sel.value });
  lab.append(sel);
  head.append(lab);
  if (L.has_file) head.append(el("span", "tag", "按 life.md 排"));
  if (L.rerolled) head.append(el("span", "tag", "今天换过"));
  head.append(btn("换一份", () => herEdit({ kind: "life", action: "reroll" })));
  box.append(head);

  // 时间轴：一整条 24 小时，每段按时长占宽；下面是列表
  const plan = L.plan || [];
  const mins = (s) => { const [h, m] = String(s).split(":"); return (+h) * 60 + (+m || 0); };
  const bar = el("div", "life-bar"); bar.setAttribute("role", "img");
  bar.setAttribute("aria-label", "今天的作息：" + plan.map((r) => `${r.start} 到 ${r.end} ${r.act}`).join("；"));
  plan.forEach((r, i) => {
    const seg = el("div", "life-seg" + (r.now ? " cur" : "") + (/睡/.test(r.act) ? " sleep" : ""));
    seg.style.flexGrow = String(Math.max(1, mins(r.end) - mins(r.start)));
    seg.title = `${r.start}-${r.end} ${r.act}`;
    seg.dataset.i = String(i % 4);
    bar.append(seg);
  });
  const ticks = el("div", "life-ticks", "");
  ["0", "6", "12", "18", "24"].forEach((h) => ticks.append(el("span", "num", h)));
  box.append(bar, ticks);
  const ol = el("ol", "life-list");
  plan.forEach((r) => {
    const li = el("li", r.now ? "cur" : "");
    li.append(el("span", "num life-time", `${r.start}–${r.end}`), el("span", "", r.act));
    if (r.now) li.append(el("span", "tag", "现在"));
    ol.append(li);
  });
  box.append(ol);

  // 她这会儿会看到
  box.append(el("h4", "", `${d.me}这会儿会看到`));
  const sees = el("div", "life-sees");
  const one = (title, lines) => {
    const c = el("div", "life-card"); c.append(el("div", "muted small", title));
    (lines && lines.length ? lines : ["（没有）"]).forEach((t) => c.append(el("p", "", t)));
    return c;
  };
  const same = JSON.stringify(L.sees || []) === JSON.stringify(L.sees_idle || []);
  sees.append(one(`${d.you}问「在干嘛」时`, L.sees), one("平时（预算够时）", same ? ["跟上面一样"] : L.sees_idle));
  box.append(sees);

  // 她今天说过的
  box.append(el("h4", "", "今天她自己说过的"));
  const form = el("form", "her-form");
  const cat = el("select"); cat.setAttribute("aria-label", "类别");
  (L.cats || []).forEach((c) => { const o = el("option", "", c.name); o.value = c.key; cat.append(o); });
  cat.value = "doing";
  const inp = field("替她补一句：在追剧 · 在图书馆 · 午饭吃了牛肉面", "", 20);
  form.append(cat, inp, (() => { const b = el("button", "primary", "记下"); b.type = "submit"; return b; })());
  form.onsubmit = (ev) => { ev.preventDefault(); if (inp.value.trim()) herEdit({ kind: "life", action: "add", cat: cat.value, text: inp.value.trim() }); };
  box.append(form);
  const ul = el("ul", "her-list");
  (L.said || []).forEach((x) => {
    const li = el("li", "her-item");
    const t = el("div", "her-text", x.text); t.append(el("span", "tag", x.cat), el("span", "tag num", x.time)); li.append(t);
    const acts = el("div", "her-acts"); acts.append(btn("删", () => herEdit({ kind: "life", action: "delete", id: x.id }), "danger")); li.append(acts);
    ul.append(li);
  });
  if (!(L.said || []).length) ul.append(el("li", "muted", "今天还没有。她在回复里说「我在…」「我刚…」「午饭吃的…」会自动记下，第二天清掉。"));
  box.append(ul);
  if ((L.said || []).length > 1) box.append(btn("全清掉", () => { if (window.confirm("清掉今天她说过的全部？")) herEdit({ kind: "life", action: "clear" }); }, "danger"));

  // 自己写
  const det = el("details", "life-file");
  det.append(el("summary", "", L.has_file ? "life.md（正在用）" : "自己写作息（存成 life.md）"));
  det.append(note("一行一个时段：「8:00-12:00 上课 / 自习」，几个备选用 / 隔开，只写开始时间就到下一行为止。[工作日] [周末] 分开写，不分就每天都用这一份。下面是现在这份，可以直接改。"));
  const ta = el("textarea", "life-text"); ta.rows = 12; ta.maxLength = 8000; ta.value = L.text || ""; ta.setAttribute("aria-label", "life.md 内容");
  const acts = el("div", "her-acts");
  const save = btn("保存", () => herEdit({ kind: "life", action: "save_file", text: ta.value }), "primary");
  acts.append(save);
  if (L.has_file) acts.append(btn("删掉 life.md，回到按身份排", () => { if (window.confirm("删掉 life.md？会留一份 life.md.bak。")) herEdit({ kind: "life", action: "delete_file" }); }, "danger"));
  det.append(ta, acts);
  box.append(det);
}

function initHer() {
  document.querySelectorAll(".tabs [role=tab]").forEach((b) => b.addEventListener("click", () => { HER.tab = b.dataset.tab; herMsg(""); renderHer(); }));
}

// ─────────────────────────────── 数据
async function stopLive() {
  if (S.sseId !== null && bridge.unsubscribeSSE) { try { await bridge.unsubscribeSSE(S.sseId); } catch (_) { /* 已断 */ } }
  S.sseId = null;
  if (S.pollTimer) { clearInterval(S.pollTimer); S.pollTimer = null; }
}

function startPoll() {
  if (S.pollTimer) return;
  setConn("poll", "每 5 秒刷新");
  S.pollTimer = setInterval(async () => {
    if (document.hidden) return;                 // v5.17.2.4 页面在后台时不问
    try { renderHeart(await bridge.apiGet("heart", { owner: S.owner })); } catch (_) { setConn("wait", "连不上"); }
  }, 5000);
}

async function startLive() {
  await stopLive();
  if (!bridge.subscribeSSE) { startPoll(); return; }
  const owner = S.owner;
  try {
    S.sseId = await bridge.subscribeSSE("live", {
      onOpen() {
        setConn("live", "实时");
        if (S.pollTimer) { clearInterval(S.pollTimer); S.pollTimer = null; }   // v5.17.2.4 实时连上了就别再轮询
      },
      onMessage(ev) {
        const d = ev && ev.parsed; if (!d || owner !== S.owner) return;
        if (ev.eventType === "error") { startPoll(); return; }
        if (d.heart) renderHeart(d.heart);
        if (d.runtime) renderFoot(d.runtime);
      },
      onError() { startPoll(); },
    }, { owner });
  } catch (_) { startPoll(); }
}

// ─────────────────────────────── v5.16 记忆实时脑图（样子照 BigFatFish 的 /brain；只看现在，不回放）
const BR = { view: null, since: 0, list: [], owner: "", timer: null, tab: "live", detailKey: "", curve: null, stats: {}, fails: 0 };
const BR_TYPE = { "听": "收到消息", "说": "她回话", "心": "心里一动", "想起": "想起", "记下": "记下", "关于他": "用上关于他的",
  "知道的": "用上知道的", "约定": "约定 / 日子", "体会": "体会", "自我": "对上自己说过的", "一天": "她的一天", "关系": "长图谱", "把关": "发前把关" };
function brSay(e) {
  const t = e.tag || "";
  switch (e.r) {
    case "听": return `${S.you}说了一句（${e.n} 字）`;
    case "说": return `${S.me}回了一句（${e.n} 字）`;
    case "心": return t ? t.replace(/^读心·/, "读心：") : "心里一动";
    case "想起": return `想起 ${e.n} 件` + (t ? `（${t}）` : "");
    case "记下": return t === "淡忘" ? `${e.n} 件慢慢淡了` : `记下一件（${t || "新的"}）`;
    case "约定": return t === "日子" ? "记着快到的日子" : `记着 ${e.n} 个约定`;
    case "一天": return t === "精力" ? "按精力调了语气" : `被问在干嘛`;
    case "关系": return `图谱里多了 ${e.n} 个关系`;
    case "把关": return "发出去前改了几句";
    case "体会": return t === "反思" ? "想明白了一件事" : "用上一条体会";
    default: return `${e.n || ""} 条`;
  }
}
function brReg(e) {
  const id = e.r === "记下" && e.tag === "淡忘" ? "decay" : (BR.view ? BR.view.trace[e.r] : "") || "output";
  return (BR.view && BR.view.region(id)) || { id, name: e.r, color: "#aab4e8" };
}
function brHms(ts) { const d = new Date(ts * 1000); return [d.getHours(), d.getMinutes(), d.getSeconds()].map((x) => String(x).padStart(2, "0")).join(":"); }
function brEl(tag, cls, text, c) { const e = el(tag, cls, text); if (c) e.style.setProperty("--c", c); return e; }

function brTab(name) {
  BR.tab = name;
  document.querySelectorAll("#b-panel [data-btab]").forEach((b) => b.setAttribute("aria-selected", b.dataset.btab === name ? "true" : "false"));
  ["live", "detail", "recall", "curve"].forEach((t) => { $("b-tab-" + t).hidden = t !== name; });
  if (name === "curve") brCurve();
}

function brLegend() {
  const box = $("b-legend"); clear(box);
  if (!BR.view) return;
  const f = BR.view.focused();
  BR.view.regions().forEach((r) => {
    const b = brEl("button", r.lit ? "" : "idle", null, r.color);
    b.type = "button"; b.setAttribute("aria-pressed", f === r.id ? "true" : "false");
    b.append(el("i"), document.createTextNode(r.name), el("small", "", r.points ? String(r.points) : ""));
    b.addEventListener("click", () => { const on = BR.view.focus(r.id); brLegend(); if (on) { brRegion(r.id); brTab("detail"); } });
    box.append(b);
  });
}

function brStats() {
  const st = BR.stats || {}, n = BR.list.filter((e) => Date.now() / 1000 - e.ts < 600).length;
  $("b-stats").textContent = `${st.memories || 0} 条记忆 · ${st.entities || 0} 个人和物 · ${st.relations || 0} 条关系 · ${st.promises || 0} 个约定`
    + (st.self ? ` · ${S.me}说过的 ${st.self} 句` : "") + ` · 这十分钟用到 ${n} 次`;
}

function brRow(e, fresh) {
  const R = brReg(e);
  const b = brEl("button", "bevrow" + (fresh ? " bnew" : ""), null, R.color);
  b.type = "button";
  const m = el("span", "bm");
  m.append(el("time", "", brHms(e.ts)), el("b", "", R.name), document.createTextNode(BR_TYPE[e.r] || e.r));
  b.append(m);
  const items = e.items || [];
  if (items.length) {
    items.slice(0, 3).forEach((it) => b.append(el("span", "bx" + (it.t === null ? " gone" : ""), it.t === null ? "（已删除）" : it.t)));
    if (items.length > 3) b.append(el("span", "bx gone", `……还有 ${items.length - 3} 条`));
  } else b.append(el("span", "bx", brSay(e)));
  b.addEventListener("click", () => {
    const first = items.find((it) => it.t !== null);
    if (first) brOpen(first.k); else { BR.view.focus(R.id); brLegend(); brRegion(R.id); brTab("detail"); }
  });
  return b;
}
function brLive(freshIds) {
  const box = $("b-evlist"); clear(box);
  const rows = BR.list.slice(-80).reverse();
  rows.forEach((e) => { const li = el("li"); li.append(brRow(e, freshIds && freshIds.has(e.id))); box.append(li); });
  $("b-empty").hidden = rows.length > 0;
  $("b-livecount").textContent = `${BR.list.length} 条`;
}

function brKV(pairs) {
  const dl = el("dl", "bkv");
  pairs.filter((p) => p[1] !== undefined && p[1] !== null && p[1] !== "").forEach(([k, v]) => { const d = el("div"); d.append(el("dt", "", k), el("dd", "", String(v))); dl.append(d); });
  return dl;
}
function brRegion(id) {
  const R = BR.view && BR.view.region(id); if (!R) return;
  const box = $("b-tab-detail"); clear(box);
  const eb = brEl("div", "beyebrow", null, R.color); eb.append(el("i"), document.createTextNode("脑区"));
  box.append(eb, el("h3", "bt", R.name), el("p", "bdesc", R.desc));
  const info = BR.view.regions().find((r) => r.id === id) || {};
  box.append(brKV([["光点", info.points || 0], ["这阵子用到", (info.count || 0) + " 次"]]));
  if (R.fns && R.fns.length) {
    box.append(el("h4", "bh", "管什么"));
    const ul = el("ul", "blist");
    R.fns.forEach((f) => {
      const li = el("li", "static"); li.style.setProperty("--c", R.color);
      li.append(el("b", "", f.name), el("small", "", f.desc), el("small", "", f.src + (f.params ? " · " + f.params.map((p) => p[0] + " " + p[1]).join("，") : "")));
      ul.append(li);
    });
    box.append(ul);
  }
  const recent = BR.list.filter((e) => brReg(e).id === id).slice(-8).reverse();
  if (recent.length) { box.append(el("h4", "bh", "刚才在这里")); const ul = el("ul", "bevlist"); recent.forEach((e) => { const li = el("li"); li.append(brRow(e)); ul.append(li); }); box.append(ul); }
  else box.append(el("p", "bhint", "这阵子还没用到这块。"));
}

async function brOpen(key) {
  if (!BR.view || !key) return;
  BR.view.select(key); BR.view.flashKey(key);
  BR.detailKey = key;
  brTab("detail");
  const box = $("b-tab-detail"); clear(box); box.append(el("p", "bhint", "翻一下…"));
  if (key === "heart") { clear(box); const eb = brEl("div", "beyebrow", null, "#d77bff"); eb.append(el("i"), document.createTextNode("情绪")); box.append(eb, el("h3", "bt", S.me + "的心"), el("p", "bdesc", "她这会儿的情绪、心境和对你的亲近、安全感，在面板最上面「" + S.me + "现在」那一块看。每次她心里一动，这颗光点会亮。")); return; }
  try {
    const d = await bridge.apiGet("brain_node", { owner: S.owner, k: key });
    if (BR.detailKey !== key) return;
    clear(box);
    if (!d || !d.ok) { box.append(el("p", "bhint", d && d.gone ? "这条已经删了（或者不是这个人的）。" : "读不到这一条。")); return; }
    const col = key[0] === "e" ? "#5af2ff" : key[0] === "s" ? "#e3a7ff" : key[0] === "p" ? "#63e6a0" : ((BR.view.kinds[(BR.view.state.byKey.get(key) || {}).rec ? BR.view.state.byKey.get(key).rec.kind : ""] || {}).color || "#ffb35c");
    const eb = brEl("div", "beyebrow", null, col);
    eb.append(el("i"), document.createTextNode({ memory: "记忆 · " + (d.kind || ""), promise: "约定", entity: "人和物", self: S.me + "说过的" }[d.type] || ""));
    box.append(eb);
    const q = brEl("p", "bquote", d.text, col); box.append(q);
    if (d.type === "memory") {
      box.append(brKV([["强度", `${d.phase}（${d.strength}）`], ["本身多重要", d.weight], ["记下", d.ago], ["最近想起", d.used || "还没有"], ["想起过", d.uses + " 次"], ["可信度", d.conf || "—"]]));
      const tags = [];
      if (d.pinned) tags.push("置顶"); if (d.locked) tags.push("锁住"); if (d.protected) tags.push("不会淡忘"); if (d.source) tags.push("来自 " + d.source);
      if (tags.length) { const t = el("div", "bchips"); tags.forEach((x) => t.append(el("span", "btag", x))); box.append(t); }
      if (d.quote) { box.append(el("h4", "bh", "他的原话")); box.append(brEl("p", "bquote", d.quote, "#b3a6ff")); }
      if (d.hooks && d.hooks.length) { box.append(el("h4", "bh", "他以后可能这么说")); const t = el("div", "bchips"); d.hooks.forEach((x) => t.append(el("span", "btag", x))); box.append(t); }
      if (d.entities && d.entities.length) { box.append(el("h4", "bh", "提到的人和物")); const t = el("div", "bchips"); d.entities.forEach((x) => { const c = brEl("span", "bchip", null, "#5af2ff"); c.append(el("i"), document.createTextNode(x)); t.append(c); }); box.append(t); }
      if (d.relations && d.relations.length) { box.append(el("h4", "bh", "从这条长出的关系")); const ul = el("ul", "blist"); d.relations.forEach((r) => { const li = el("li", "static", `${r.s} ${r.rel} ${r.t}` + (r.past ? "（以前）" : "")); ul.append(li); }); box.append(ul); }
      BR.curve = { key, text: d.text, curve: d.curve, protected: d.protected, phase: d.phase };
      const go = el("button", "bbtn", "看它接下来怎么淡 →"); go.type = "button"; go.style.marginTop = "14px"; go.addEventListener("click", () => brTab("curve")); box.append(go);
    } else if (d.type === "promise") {
      box.append(brKV([["状态", d.status], ["什么时候", d.due || "没说"], ["说定", d.ago]]));
    } else if (d.type === "entity") {
      if (d.aliases && d.aliases.length) box.append(el("p", "bsrc", "也叫 " + d.aliases.join("、")));
      if (d.relations && d.relations.length) { box.append(el("h4", "bh", "关系")); const ul = el("ul", "blist"); d.relations.forEach((r) => ul.append(el("li", "static", `${r.s} ${r.rel} ${r.t}` + (r.past ? "（以前）" : "")))); box.append(ul); }
      box.append(el("h4", "bh", d.memories && d.memories.length ? `${S.me}记得的 ${d.memories.length} 件` : "还没有直接提到它的记忆"));
      if (d.memories && d.memories.length) { const ul = el("ul", "blist"); d.memories.forEach((m) => { const li = el("li", "static"); li.append(document.createTextNode(m.text), el("small", "", m.ago)); ul.append(li); }); box.append(ul); }
    } else if (d.type === "self") {
      box.append(brKV([["说过", d.times + " 次"], ["第一次", d.ago]]));
      if (d.was) box.append(el("p", "bhint", "以前说的是：" + d.was));
    }
    const nb = (BR.view.select(key) || {}).neighbors || [];
    if (nb.length) { box.append(el("h4", "bh", "连着的")); const t = el("div", "bchips"); nb.forEach((m) => { const c = brEl("button", "bchip", null, m.color); c.type = "button"; c.append(el("i"), document.createTextNode(m.name.length > 16 ? m.name.slice(0, 16) + "…" : m.name)); c.addEventListener("click", () => brOpen(m.key)); t.append(c); }); box.append(t); }
  } catch (err) { clear(box); box.append(el("p", "berr", "读不到：" + (err && err.message ? err.message : err))); }
}

function brCurve() {
  const box = $("b-curvebody");
  const c = BR.curve;
  if (!c || !c.curve || !c.curve.length) return;
  clear(box);
  box.append(brEl("p", "bquote", c.text, "#ffb35c"));
  const pts = c.curve, last = pts[pts.length - 1][1], mid = (pts.find((p) => p[0] >= 30) || pts[pts.length - 1])[1];
  const tiles = el("div", "btiles");
  [["现在", pts[0][1]], ["30 天后", mid], ["60 天后", last]].forEach(([k, v]) => { const t = el("div", "btile"); t.append(el("b", "", v.toFixed(2)), el("span", "", k)); tiles.append(t); });
  box.append(tiles);
  const W = 320, Hh = 170, pad = 26, xs = (d) => pad + d / 60 * (W - pad - 8), ys = (v) => 10 + (1 - v) * (Hh - 34);
  const NS = "http://www.w3.org/2000/svg", svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${Hh}`); svg.setAttribute("id", "b-curve"); svg.setAttribute("aria-label", "接下来 60 天的强度");
  const mk = (tag, at) => { const e = document.createElementNS(NS, tag); Object.entries(at).forEach(([k, v]) => e.setAttribute(k, String(v))); svg.append(e); return e; };
  [0, 0.25, 0.5, 0.75, 1].forEach((v) => { mk("line", { x1: pad, x2: W - 8, y1: ys(v), y2: ys(v), stroke: "rgba(150,165,255,.15)" }); const t = mk("text", { x: 2, y: ys(v) + 4, fill: "#8f99ca", "font-size": 10 }); t.textContent = v.toFixed(2); });
  [0, 15, 30, 45, 60].forEach((d) => { const t = mk("text", { x: xs(d) - 8, y: Hh - 4, fill: "#8f99ca", "font-size": 10 }); t.textContent = d + "天"; });
  mk("polyline", { points: pts.map((p) => `${xs(p[0]).toFixed(1)},${ys(p[1]).toFixed(1)}`).join(" "), fill: "none", stroke: "#ffe57a", "stroke-width": 2 });
  mk("circle", { cx: xs(0), cy: ys(pts[0][1]), r: 3.5, fill: "#ffe57a" });
  box.append(svg);
  box.append(el("p", "bhint", c.protected ? "这条本身重要到了保护线，不会自己淡下去。" : "这是假设这 60 天里没人再提起它。只要她想起一次（他又提到、被检索到），强度就会回升、以后也掉得更慢。"));
}

async function brRecall() {
  const q = $("b-q").value.trim(); if (!q || !BR.view) return;
  const btn = $("b-run"); btn.disabled = true;
  const box = $("b-result"); clear(box); box.append(el("p", "bhint", "找一下…"));
  try {
    const d = await bridge.apiGet("recall", { owner: S.owner, q });
    clear(box);
    const hits = (d.hits || []).map((h) => ({ k: "m" + h.id, passed: true, h })), below = (d.below || []).map((h) => ({ k: "m" + h.id, passed: false, h }));
    BR.view.demoRecall(hits.concat(below));
    box.append(el("p", "bhint", `门槛 ${Number(d.threshold || 0).toFixed(2)} · 最多放 ${d.limit || 0} 条` + (d.vector ? " · 带上了向量" : " · 只用了全文") + (d.expanded ? ` · 换成「${d.expanded}」找的` : "")));
    if (!hits.length) box.append(el("p", "bhint", "这句话她什么都想不起来。"));
    hits.concat(below).forEach((x, i) => {
      const h = x.h, b = brEl("button", "bhit", null, x.passed ? "#ffe57a" : "#9aa4d6"); b.type = "button";
      const m = el("span", "bm");
      m.append(brEl("span", "btag c", x.passed ? "#" + (i + 1) + " 会想起" : "差一点", x.passed ? "#ffe57a" : "#9aa4d6"), el("span", "btag", h.kind || ""), el("span", "btag", "相关 " + Number(h.rel || 0).toFixed(2)));
      b.append(m, el("span", "bx", h.text));
      (h.why || []).slice(0, 3).forEach((w) => b.append(el("span", "bl", w)));
      b.addEventListener("click", () => brOpen(x.k));
      box.append(b);
    });
  } catch (err) { clear(box); box.append(el("p", "berr", "没查成：" + (err && err.message ? err.message : err))); }
  finally { setTimeout(() => { btn.disabled = false; }, 1500); }
}

function brConn(ok) {
  $("b-conn").className = "bpill " + (ok ? "ok" : "down");
  $("b-conntext").textContent = ok ? "实时 · 每 3 秒" : "连不上，过会儿再试";
}

async function brPoll() {
  if (!BR.view || document.hidden || !S.owner || BR.owner !== S.owner) return;
  try {
    const owner = S.owner;
    const d = await bridge.apiGet("brain_events", { owner, since: String(BR.since) });
    if (owner !== S.owner) return;
    BR.fails = 0; brConn(true);
    const evs = (d.events || []).filter((e) => !BR.list.some((x) => x.id === e.id));
    if (evs.length) {
      BR.since = Math.max(BR.since, ...evs.map((e) => e.ts));
      BR.list = BR.list.concat(evs).slice(-300);
      BR.view.push(evs);
      brLive(new Set(evs.map((e) => e.id)));
    }
    brStats(); brLegend();
  } catch (_) { if (++BR.fails >= 2) brConn(false); }
}

function brInset() {
  const cv = $("brain"), rc = cv.getBoundingClientRect(), lg = $("b-legend").getBoundingClientRect(), pn = $("b-panel").getBoundingClientRect();
  if (rc.width > 860) return { left: lg.right - rc.left + 8, right: rc.right - pn.left + 8, top: 60, bottom: 20 };
  return { left: 0, right: 0, top: lg.bottom - rc.top + 6, bottom: rc.bottom - pn.top + 6 };
}

function brInit() {
  if (!window.SBBrain) { $("b-stats").textContent = "脑图脚本没加载上（brain.js）。"; return; }
  BR.view = window.SBBrain.create($("brain"), {
    reduceMotion, font: tok("--page-font"), me: S.me, inset: brInset,
    onSelect: (n) => { if (!n) return; if (n.type === "region") { brLegend(); brRegion(n.region); brTab("detail"); } else if (n.key) brOpen(n.key); else if (n.fn) { const box = $("b-tab-detail"); clear(box); const eb = brEl("div", "beyebrow", null, n.color); eb.append(el("i"), document.createTextNode(n.regionName)); box.append(eb, el("h3", "bt", n.fn.name), el("p", "bdesc", n.fn.desc), el("p", "bsrc", n.fn.src)); if (n.fn.params) box.append(brKV(n.fn.params)); brTab("detail"); } },
    onHover: (n, p) => {
      const tip = $("b-tip");
      if (!n || !p) { tip.hidden = true; return; }
      $("b-tipm").textContent = n.fn ? n.fn.name : (n.name || "").slice(0, 60);
      const kn = n.kind && BR.view.kinds[n.kind] ? BR.view.kinds[n.kind].name : "";
      $("b-tips").textContent = n.type === "hub" ? "脑区 · 点开看它管什么" : n.fn ? n.regionName + " · " + n.fn.src : n.regionName + (kn ? " · " + kn : "");
      tip.hidden = false;
      const W = $("bapp").clientWidth;
      tip.style.left = Math.min(p[0] + 14, W - 270) + "px"; tip.style.top = (p[1] + 14) + "px";
    },
  });
  document.querySelectorAll("#b-panel [data-btab]").forEach((b) => b.addEventListener("click", () => brTab(b.dataset.btab)));
  $("b-clear").addEventListener("click", () => { BR.list = []; brLive(); brStats(); });
  $("b-run").addEventListener("click", brRecall);
  $("b-q").addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); brRecall(); } });
  $("b-rot").setAttribute("aria-pressed", reduceMotion ? "false" : "true");
  $("b-rot").addEventListener("click", () => { const v = BR.view.setSpin($("b-rot").getAttribute("aria-pressed") !== "true"); $("b-rot").setAttribute("aria-pressed", v ? "true" : "false"); });
  $("b-reset").addEventListener("click", () => { BR.view.reset(); brLegend(); });
  $("b-full").addEventListener("click", () => { const a = $("bapp"); if (document.fullscreenElement) document.exitFullscreen(); else if (a.requestFullscreen) a.requestFullscreen().catch(() => {}); });
  $("b-fold").addEventListener("click", () => { const p = $("b-panel"), f = !p.classList.contains("folded"); p.classList.toggle("folded", f); $("bapp").classList.toggle("pfold", f); $("b-fold").setAttribute("aria-expanded", f ? "false" : "true"); $("b-fold").textContent = f ? "▴" : "▾"; });
  BR.timer = setInterval(brPoll, 3000);
}

async function loadBrain(owner) {
  if (!BR.view) brInit();
  if (!BR.view) return;
  BR.owner = ""; BR.list = []; BR.curve = null; BR.detailKey = "";
  clear($("b-tab-detail")); $("b-tab-detail").append(el("p", "bhint", "在图上点一个光点或脑区，这里会写它是什么。"));
  clear($("b-result"));
  try {
    const d = await bridge.apiGet("brain", { owner });
    if (owner !== S.owner) return;
    if (d.on === false) { $("brain-sec").hidden = true; return; }
    $("brain-sec").hidden = false;
    BR.stats = d.stats || {};
    BR.view.setData(d);
    BR.list = (d.events || []).slice(-300);
    BR.since = BR.list.length ? BR.list[BR.list.length - 1].ts : (d.now || Date.now() / 1000);
    BR.view.warm(BR.list, d.now);
    BR.owner = owner;
    const mp = $("b-mode"); mp.hidden = d.mode !== "基础"; mp.textContent = "基础档：后台不整理，记下靠" + S.me + "自己";
    brConn(true); brLegend(); brLive(); brStats(); brTab("live");
  } catch (err) {
    brConn(false);
    $("b-stats").textContent = "脑图读不到：" + (err && err.message ? err.message : err) + "（10 秒后再试）";
    // v5.17.2.4 一次网络抖动以后就再也不试了（brPoll 要求 BR.owner 已经对上）
    setTimeout(() => { if (S.owner === owner && BR.owner !== owner) loadBrain(owner); }, 10000);
  }
}

async function load(owner) {
  S.owner = owner;
  clear($("detail")); $("detail").append(el("p", "muted", "点一个名字，看她记得的跟它有关的事。"));
  try {
    const [ov, g] = await Promise.all([bridge.apiGet("overview", { owner }), bridge.apiGet("graph", { owner })]);
    if (owner !== S.owner) return;
    renderHeart(ov.heart); renderCalendar(ov.calendar || []); renderCurve(ov.curve || []);
    renderMemory(ov); renderFoot(ov.runtime);
    S.you = g.you || S.you; setGraph(g);
    clear($("probe-out")); LIB.q = ""; LIB.trash = false; $("lib-q").value = ""; $("lib-msg").textContent = "";
    $("lib-trash").setAttribute("aria-pressed", "false");
    loadLib(1);
    herMsg(""); loadHer();
    loadBrain(owner);
    startLive();
  } catch (err) {
    setConn("wait", "读不到数据");
    $("h-emo").textContent = "读不到"; $("h-second").textContent = String(err && err.message ? err.message : err);
  }
}

async function main() {
  if (!bridge) {
    document.body.textContent = "这个页面要在 AstrBot 后台里打开：插件 → 常驻自我块 → 她的心。";
    return;
  }
  const ctx = await bridge.ready();
  if (ctx && typeof ctx.isDark === "boolean" && !document.documentElement.dataset.theme) {
    document.documentElement.dataset.theme = ctx.isDark ? "dark" : "light";
  }
  if (bridge.onContext) bridge.onContext(() => { if (S.heart) renderHeart(S.heart); if (GV) { GV.refreshTheme(); renderLegend(); } });
  initGraph();
  initHer();
  $("probe-form").addEventListener("submit", runProbe);
  $("lib-form").addEventListener("submit", (ev) => { ev.preventDefault(); LIB.q = $("lib-q").value.trim(); LIB.trash = false; $("lib-trash").setAttribute("aria-pressed", "false"); loadLib(1); });
  $("lib-trash").addEventListener("click", () => {
    LIB.trash = !LIB.trash; $("lib-trash").setAttribute("aria-pressed", LIB.trash ? "true" : "false"); loadLib(1);
  });
  if (!reduceMotion) requestAnimationFrame(ecgLoop);
  const sel = $("owner");
  try {
    const o = await bridge.apiGet("owners");
    clear(sel);
    (o.owners || []).forEach((r) => {
      const op = el("option", "", r.label + (r.memories ? ` · ${r.memories} 条` : "")); op.value = r.id; sel.append(op);
    });
    if (!(o.owners || []).length) { const op = el("option", "", "还没有人"); op.value = ""; sel.append(op); }
    sel.value = o.default || "";
    sel.addEventListener("change", () => load(sel.value));
    window.addEventListener("beforeunload", () => { stopLive(); });
    await load(sel.value);
  } catch (err) {
    setConn("wait", "读不到数据");
    // v5.17.2.6 这里失败的真正原因几乎都是：页面是直接在浏览器里打开的 HTML 文件，
    // 不是从 AstrBot 后台的插件视图里点开的，所以 AstrBot 没注入 bridge（window.AstrBotPluginView）。
    // 版本太旧只是另一种可能，不是主因，原来那句话误导人。
    $("h-emo").textContent = "读不到";
    $("h-second").textContent = bridge
      ? "连上了桥，但接口没答上来（看 /自检 的「拿掉插件工具」那几行，或者重启一下 AstrBot）。"
      : "这页要从 AstrBot 后台「插件 → 常驻自我块」里点「她的心」打开，不是直接拿这个 HTML 文件在浏览器里开——那样 AstrBot 不会把页面需要的桥接进来。";
  }
}

main();
