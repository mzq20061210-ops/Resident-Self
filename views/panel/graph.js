// 她的心 · 动态记忆图谱（v5.3，v5.9 重画）。没有第三方库，离线可用；普通脚本，挂在 window.SBGraph 上。
// 参考的做法：force-graph（缩放平移、悬停高亮邻居、关系线上流动的光点、渐变的线）、Obsidian 图谱及其插件
// （分组上色、按时间回放、最近活跃的发光、局部图谱只看周边几层、名字随缩放淡入）、Graphiti（每条关系有生效 / 失效时间）、
// AntV G6 的插件（Bubble Sets 圈子轮廓、小地图、时间轴）、sigma.js / ipysigma（节点光晕、图标、名字按密度挑着画）。
(function (root) {
  "use strict";

  const PALETTE = ["#e2486a", "#4f7fb0", "#d68b2c", "#3f9a7a", "#8a63c9", "#c2569a", "#6b8f2e", "#b0704a", "#3a9fb5", "#9a7d3a"];
  const TYPE_COLOR = { "人": "#e2486a", "人物": "#e2486a", "宠物": "#d68b2c", "动物": "#d68b2c", "地点": "#3f9a7a",
    "地方": "#3f9a7a", "作品": "#8a63c9", "组织": "#4f7fb0", "公司": "#4f7fb0" };
  const TYPE_LABEL = [["人", "#e2486a"], ["宠物", "#d68b2c"], ["地点", "#3f9a7a"], ["作品", "#8a63c9"], ["组织", "#4f7fb0"], ["其他", ""]];
  // v5.9：节点里的小图标（够大的时候才画）。没有类型的不画，免得满屏符号
  const TYPE_ICON = { "人": "人", "人物": "人", "宠物": "🐾", "动物": "🐾", "地点": "◎", "地方": "◎", "作品": "♪", "组织": "▦", "公司": "▦" };
  // v5.15.1.4 她刚想起的（参考 BigFatFish 的实时脑图：用到哪块记忆，哪块就亮）：金色，十分钟里慢慢暗下去
  const GOLD = [245, 184, 65];
  const LIT_SEC = 600;

  function rgb(hex) {
    const h = String(hex || "").trim();
    let m = h.match(/^#([0-9a-f]{6})$/i);
    if (m) return [parseInt(m[1].slice(0, 2), 16), parseInt(m[1].slice(2, 4), 16), parseInt(m[1].slice(4, 6), 16)];
    m = h.match(/^#([0-9a-f]{3})$/i);
    if (m) return m[1].split("").map((c) => parseInt(c + c, 16));
    m = h.match(/rgba?\(([^)]+)\)/i);
    if (m) return m[1].split(",").slice(0, 3).map((x) => parseFloat(x) || 0);
    return [150, 150, 150];
  }
  function css(c, a) { return `rgba(${Math.round(c[0])},${Math.round(c[1])},${Math.round(c[2])},${a === undefined ? 1 : a})`; }
  function mix(a, b, t) { t = Math.max(0, Math.min(1, t)); return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]; }
  function hash(s) { let h = 2166136261; for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); } return (h >>> 0) / 4294967296; }
  function ago(ts, now) {
    const d = Math.max(0, now - ts);
    if (d < 3600) return Math.max(1, Math.round(d / 60)) + " 分钟前";
    if (d < 86400) return Math.round(d / 3600) + " 小时前";
    if (d < 86400 * 30) return Math.round(d / 86400) + " 天前";
    return Math.round(d / 86400 / 30) + " 个月前";
  }

  function create(canvas, opts) {
    opts = opts || {};
    const tok = opts.tok || (() => "");
    const reduce = !!opts.reduceMotion;
    const raf = opts.raf || (root.requestAnimationFrame ? root.requestAnimationFrame.bind(root) : (f) => setTimeout(() => f(Date.now()), 16));
    const clock = opts.clock || (() => (root.performance && root.performance.now ? root.performance.now() : Date.now()));
    const S = {
      nodes: [], edges: [], by: new Map(), adj: new Map(), cam: { x: 0, y: 0, k: 1 }, camT: null,
      w: 1, h: 1, dpr: 1, alpha: 0, mode: "group", time: null, range: null, now: Date.now() / 1000,
      you: "他", dead: false, hover: null, sel: null, drag: null, pan: null, pointers: new Map(), pinch: null, moved: false,
      running: false, play: null, frame: 0, colors: null, mouse: null, lastDraw: 0, fitted: false,
      // v5.9
      local: 0, showPast: true, hoverEdge: null, mini: null, miniDrag: false, hulls: [], hullAt: -1,
      // v5.15.1.4
      recv: Date.now() / 1000, litSeen: new Map(), comets: [], bursts: [], minN: 1,
    };
    // 她刚想起它多久了 → 亮度 0~1（服务器给的是想起的时刻，这边按收到数据以后过了多久往后推）
    function nowS() { return S.now + (Date.now() / 1000 - S.recv); }
    function litK(x) {
      if (!x || !x.lit) return 0;
      return Math.max(0, Math.min(1, 1 - (nowS() - x.lit) / LIT_SEC));
    }
    function selfNode() {
      return S.by.get(S.you) || S.nodes.find((n) => n.self && n.vis) || null;
    }

    // ── 颜色（跟着后台深浅色走；每隔一阵重新读一次）
    function theme() {
      const g = (n, d) => rgb(tok(n) || d);
      S.colors = { bg: g("--page-bg", "#ffffff"), panel: g("--page-panel", "#faf7f7"), line: g("--page-line", "#ece6e7"),
        ink: g("--page-ink", "#2a2326"), sub: g("--page-sub", "#6e6468"), mute: g("--page-mute", "#a39a9d"),
        rose: g("--page-rose", "#e2486a"), slate: g("--page-slate", "#4f6d8a") };
      const bg = S.colors.bg;
      S.dark = (bg[0] + bg[1] + bg[2]) / 3 < 110;
    }
    theme();

    function colorOf(n) {
      const C = S.colors;
      if (n.self) return C.ink;
      if (S.mode === "mood") {
        if (n.mood === null || n.mood === undefined) return C.mute;
        return n.mood >= 0 ? mix(C.mute, C.rose, Math.min(1, n.mood / 0.6)) : mix(C.mute, C.slate, Math.min(1, -n.mood / 0.6));
      }
      if (S.mode === "type") return rgb(TYPE_COLOR[n.type] || "") .every((x) => x === 150) ? C.mute : rgb(TYPE_COLOR[n.type]);
      if (n.group > 0) return rgb(PALETTE[(n.group - 1) % PALETTE.length]);
      return mix(C.mute, C.rose, 0.18);      // 只跟「他」连着的：偏暖的灰
    }

    // ── 数据
    function setData(g) {
      g = g || {};
      S.now = g.now || Date.now() / 1000;
      S.recv = Date.now() / 1000;
      S.range = g.range || null;
      const old = S.by;
      S.by = new Map();
      S.nodes = (g.nodes || []).map((n, i, all) => {
        const o = old.get(n.id);
        const r = n.self ? 15 : Math.min(22, 5.5 + 3.1 * Math.sqrt(Math.max(0, n.n || 0)));
        const node = Object.assign({}, n, {
          r, x: o ? o.x : 0, y: o ? o.y : 0, vx: 0, vy: 0, fixed: false,
          appear: o ? o.appear : 0, seed: hash(n.id), vis: true, deg: 0, live: 0,
          rgb: null, placed: !!o,
        });
        S.by.set(n.id, node);
        return node;
      });
      // 没位置的：按圈子分扇区摆开（同一圈子挨着，图一开始就有形状）
      const groups = [...new Set(S.nodes.map((n) => n.group))].sort((a, b) => a - b);
      S.nodes.forEach((n) => {
        if (n.placed) return;
        if (n.self) { n.x = 0; n.y = 0; return; }
        const gi = Math.max(0, groups.indexOf(n.group));
        const ang = (gi / Math.max(1, groups.length)) * Math.PI * 2 + n.seed * 1.1;
        const rad = 120 + 160 * n.seed;
        n.x = Math.cos(ang) * rad; n.y = Math.sin(ang) * rad;
      });
      S.edges = [];
      S.adj = new Map(S.nodes.map((n) => [n.id, new Set()]));
      const pairCount = new Map();
      (g.edges || []).forEach((e) => {
        const a = S.by.get(e.s), b = S.by.get(e.t);
        if (!a || !b || a === b) return;
        const key = a.id < b.id ? a.id + "\u0000" + b.id : b.id + "\u0000" + a.id;
        const idx = pairCount.get(key) || 0;
        pairCount.set(key, idx + 1);
        S.edges.push(Object.assign({}, e, { a, b, key, idx, seed: hash(e.s + e.rel + e.t), vis: true, pastNow: !!e.past, appear: 1 }));
        S.adj.get(a.id).add(b.id); S.adj.get(b.id).add(a.id);
        a.deg++; b.deg++;
        if (!e.past) { a.live++; b.live++; }
      });
      S.edges.forEach((e) => { e.count = pairCount.get(e.key); });
      // v5.9：刷新时新冒出来的人和物，从它已经在场的邻居身边长出来（不是随便丢在一个扇区里）
      if (S.fitted) {
        S.nodes.forEach((n) => {
          if (n.placed || n.self) return;
          const nb = [...(S.adj.get(n.id) || [])].map((id) => S.by.get(id)).find((m) => m && m.placed);
          if (nb) { n.x = nb.x + (n.seed - 0.5) * 50; n.y = nb.y + (hash(n.id + "y") - 0.5) * 50; }
          n.born = true;
        });
      }
      S.nodes.forEach((n) => { n.rgb = colorOf(n); n.fresh = false; });
      // 「新」：这一天里第一次提到的。最多标 5 个；一大半都是新的（刚装好）就都不标——没什么好突出的
      const fr = S.nodes.filter((n) => !n.self && (S.now - (n.first || 0)) < 86400).sort((a, b) => (b.first || 0) - (a.first || 0));
      if (fr.length && fr.length <= Math.max(2, S.nodes.length * 0.4)) fr.slice(0, 5).forEach((n) => { n.fresh = true; });
      if (S.sel && !S.by.has(S.sel.id)) S.sel = null;
      S.sel = S.sel ? S.by.get(S.sel.id) : null;
      S.hover = null;
      apply();
      // v5.15.1.4 这次刷新里新亮起来的：从「他」那里放一道光过去（两分钟以前想起的就只亮着，不再放）
      const src = selfNode();
      S.nodes.forEach((n) => {
        if (!n.lit || n.self) return;
        const seen = S.litSeen.get(n.id) || 0;
        if (n.lit > seen) {
          S.litSeen.set(n.id, n.lit);
          if (!reduce && src && src !== n && nowS() - n.lit < 120 && S.comets.length < 8)
            S.comets.push({ a: src, b: n, t0: null, dur: 1300 + S.comets.length * 160, delay: S.comets.length * 220 });
        }
      });
      // 第一次：先在后台把布局算稳，再一个个「长」出来（不会一开始乱跳）
      if (!S.fitted) {
        S.alpha = 1;
        for (let i = 0; i < 260; i++) tick();
        S.alpha = 0.08;
        saveHome();
        S.nodes.forEach((n, i) => { n.appear = reduce ? 1 : -Math.min(1.2, (n.self ? 0 : 0.15 + i * 0.025)); });
        fit(true);
        S.fitted = S.nodes.length > 0;
      } else {
        S.alpha = Math.max(S.alpha, 0.5);
      }
      wake();
    }

    function saveHome() { S.nodes.forEach((n) => { n.hx = n.x; n.hy = n.y; }); }

    // 时间回放：只看那一刻已经提到过的人和物、已经成立的关系；那时已经失效的画成虚线
    function apply() {
      const T = S.time;
      S.nodes.forEach((n) => {
        const was = n.vis;
        n.vis = T === null || n.self || (n.first || 0) <= T;
        // v5.15.1.4 只看提到至少 N 次的（参考 dsh-hindsight-manager 的 min mentions）；选中的、刚想起的照样留着
        n.cut = !!(n.vis && S.minN > 1 && !n.self && (n.n || 0) < S.minN && n !== S.sel && litK(n) <= 0);
        if (n.cut) n.vis = false;
        if (n.vis && !was) {
          n.appear = reduce ? 1 : 0;
          n.vx = 0; n.vy = 0;
          if (n.hx !== undefined) { n.x = n.hx; n.y = n.hy; }   // 回放时在它「本来的位置」长出来，图不会乱挤
          else {
            // 没见过的新点放在已经在场的邻居旁边，看起来像从那里长出来
            const nb = [...(S.adj.get(n.id) || [])].map((id) => S.by.get(id)).find((m) => m && m.vis && m !== n);
            if (nb) { n.x = nb.x + (n.seed - 0.5) * 40; n.y = nb.y + (hash(n.id + "y") - 0.5) * 40; }
          }
        }
      });
      S.edges.forEach((e) => {
        e.vis = e.a.vis && e.b.vis && (T === null || (e.from || 0) <= T);
        e.pastNow = T === null ? !!e.past : (e.to !== null && e.to !== undefined && e.to <= T);
        if (!S.showPast && e.pastNow) e.vis = false;
      });
      // v5.9 局部图谱（Obsidian 的 local graph）：选中一个名字时，只看它周边几层
      if (S.local > 0 && S.sel && S.sel.vis) {
        const keep = new Set([S.sel.id]);
        let front = [S.sel.id];
        for (let d = 0; d < S.local; d++) {
          const nxt = [];
          front.forEach((id) => S.edges.forEach((e) => {
            if (!e.vis) return;
            const o = e.a.id === id ? e.b.id : e.b.id === id ? e.a.id : null;
            if (o && !keep.has(o)) { keep.add(o); nxt.push(o); }
          }));
          front = nxt;
        }
        S.nodes.forEach((n) => { if (!keep.has(n.id)) n.vis = false; });
        S.edges.forEach((e) => { if (!(keep.has(e.a.id) && keep.has(e.b.id))) e.vis = false; });
      }
      S.hullAt = -1;
    }

    function setTime(t) {
      const before = S.nodes.filter((n) => n.vis).length;
      S.time = (t === null || t === undefined) ? null : +t;
      apply();
      // 回放 / 拖时间时只轻轻动一下：大家都在自己的位置上，新来的长出来就行
      if (S.nodes.filter((n) => n.vis).length !== before) S.alpha = Math.max(S.alpha, S.time === null ? 0.3 : 0.06);
      wake();
    }

    function setMode(m) {
      S.mode = m;
      S.nodes.forEach((n) => { n.rgb = colorOf(n); });
      wake();
    }

    function legend() {
      if (S.mode === "mood") return [{ color: css(S.colors.rose), label: "提起时开心" }, { color: css(S.colors.mute), label: "说不好 / 没记录" },
        { color: css(S.colors.slate), label: "提起时难过、担心" }];
      if (S.mode === "type") {
        const have = new Set(S.nodes.filter((n) => !n.self).map((n) => (TYPE_COLOR[n.type] ? n.type : "其他")));
        return TYPE_LABEL.filter(([k]) => have.has(k) || (k === "人" && have.has("人物")) || (k === "宠物" && have.has("动物")) ||
          (k === "地点" && have.has("地方")) || (k === "组织" && have.has("公司")))
          .map(([k, c]) => ({ color: c || css(S.colors.mute), label: k }));
      }
      const by = new Map();
      S.nodes.forEach((n) => { if (n.group > 0) { const cur = by.get(n.group); if (!cur || n.n > cur.n) by.set(n.group, n); } });
      const out = [...by.entries()].sort((a, b) => a[0] - b[0]).slice(0, 6)
        .map(([g, n]) => ({ color: PALETTE[(g - 1) % PALETTE.length], label: n.id + " 那一圈" }));
      if (S.nodes.some((n) => n.group === -1)) out.push({ color: css(mix(S.colors.mute, S.colors.rose, 0.18)), label: `只跟${S.you}有关的` });
      return out;
    }

    // ── 物理：斥力 + 弹簧 + 同圈子相互吸引 + 向中心的引力；「他 / 我」钉在中间附近
    function tick() {
      const ns = S.nodes.filter((n) => n.vis);
      const al = S.alpha;
      for (let i = 0; i < ns.length; i++) {
        const a = ns[i];
        for (let j = i + 1; j < ns.length; j++) {
          const b = ns[j];
          let dx = b.x - a.x, dy = b.y - a.y;
          let d2 = dx * dx + dy * dy;
          if (d2 < 0.01) { dx = (a.seed - b.seed) || 0.1; dy = 0.1; d2 = dx * dx + dy * dy; }
          const d = Math.sqrt(d2);
          const min = a.r + b.r + 10;
          let f = (900 + 30 * (a.r + b.r)) / Math.max(d2, 64) * al;
          if (d < min) f += (min - d) * 0.25;
          const fx = dx / d * f, fy = dy / d * f;
          a.vx -= fx; a.vy -= fy; b.vx += fx; b.vy += fy;
        }
      }
      S.edges.forEach((e) => {
        if (!e.vis) return;
        const a = e.a, b = e.b;
        const dx = b.x - a.x, dy = b.y - a.y;
        const d = Math.sqrt(dx * dx + dy * dy) || 0.01;
        const L = 58 + (a.r + b.r) * 1.3 + (e.pastNow ? 34 : 0) + (a.self || b.self ? 30 : 0);
        const k = (a.group === b.group && a.group > 0 ? 0.075 : 0.05) * al;
        const f = (d - L) * k;
        const fx = dx / d * f, fy = dy / d * f;
        a.vx += fx; a.vy += fy; b.vx -= fx; b.vy -= fy;
      });
      const cen = new Map();
      ns.forEach((n) => { if (n.group > 0) { const c = cen.get(n.group) || [0, 0, 0]; c[0] += n.x; c[1] += n.y; c[2]++; cen.set(n.group, c); } });
      ns.forEach((n) => {
        if (n.group > 0) { const c = cen.get(n.group); if (c[2] > 1) { n.vx += (c[0] / c[2] - n.x) * 0.018 * al; n.vy += (c[1] / c[2] - n.y) * 0.018 * al; } }
        const g = n.self ? 0.08 : 0.012;
        n.vx -= n.x * g * al; n.vy -= n.y * g * al;
      });
      ns.forEach((n) => {
        if (n.fixed) { n.vx = 0; n.vy = 0; return; }
        n.vx *= 0.6; n.vy *= 0.6;
        const sp = Math.hypot(n.vx, n.vy);
        if (sp > 30) { n.vx *= 30 / sp; n.vy *= 30 / sp; }
        n.x += n.vx; n.y += n.vy;
      });
      S.alpha *= 0.986;
      if (S.alpha < 0.002) S.alpha = 0;
    }

    // ── 相机
    function resize() {
      const r = canvas.getBoundingClientRect();
      S.dpr = root.devicePixelRatio || 1;
      S.w = Math.max(1, r.width); S.h = Math.max(1, r.height);
      const W = Math.round(S.w * S.dpr), H = Math.round(S.h * S.dpr);
      if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }
    }
    function toWorld(sx, sy) { return [(sx - S.w / 2) / S.cam.k + S.cam.x, (sy - S.h / 2) / S.cam.k + S.cam.y]; }
    function toScreen(x, y) { return [(x - S.cam.x) * S.cam.k + S.w / 2, (y - S.cam.y) * S.cam.k + S.h / 2]; }
    function fit(now) {
      resize();
      const ns = S.nodes.filter((n) => n.vis);
      if (!ns.length) { S.camT = { x: 0, y: 0, k: 1 }; if (now) S.cam = Object.assign({}, S.camT); return; }
      let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
      ns.forEach((n) => { x0 = Math.min(x0, n.x - n.r); y0 = Math.min(y0, n.y - n.r); x1 = Math.max(x1, n.x + n.r); y1 = Math.max(y1, n.y + n.r); });
      const pad = 46;
      const k = Math.max(0.25, Math.min(2.2, Math.min((S.w - pad * 2) / Math.max(40, x1 - x0), (S.h - pad * 2) / Math.max(40, y1 - y0))));
      S.camT = { x: (x0 + x1) / 2, y: (y0 + y1) / 2, k };
      if (now || reduce) { S.cam = Object.assign({}, S.camT); S.camT = null; }
      wake();
    }
    function zoomAt(sx, sy, f) {
      const [wx, wy] = toWorld(sx, sy);
      const k = Math.max(0.25, Math.min(4, S.cam.k * f));
      S.cam.k = k;
      S.cam.x = wx - (sx - S.w / 2) / k; S.cam.y = wy - (sy - S.h / 2) / k;
      S.camT = null;
      wake();
    }
    function focus(name) {
      const n = typeof name === "string" ? S.by.get(name) : name;
      if (!n) return;
      if (!n.vis && S.time !== null) setTime(null);
      S.sel = n;
      if (S.local) { apply(); S.alpha = Math.max(S.alpha, 0.35); }
      S.camT = { x: n.x, y: n.y, k: Math.max(S.cam.k, 1.4) };
      if (reduce) { S.cam = Object.assign({}, S.camT); S.camT = null; }
      wake();
    }
    function find(q) {
      q = String(q || "").trim();
      if (!q) return null;
      const exact = S.by.get(q);
      if (exact) return exact.id;
      const hit = S.nodes.filter((n) => n.id.includes(q)).sort((a, b) => b.n - a.n)[0];
      return hit ? hit.id : null;
    }

    // ── 画
    function ctrl(e) {
      const a = e.a, b = e.b;
      const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
      if (e.count <= 1) return [mx, my];
      const [p, q] = a.id < b.id ? [a, b] : [b, a];
      const dx = q.x - p.x, dy = q.y - p.y, d = Math.hypot(dx, dy) || 1;
      const off = (e.idx - (e.count - 1) / 2) * 26;
      return [mx - dy / d * off, my + dx / d * off];
    }
    function bez(a, c, b, u) {
      const v = 1 - u;
      return [v * v * a.x + 2 * v * u * c[0] + u * u * b.x, v * v * a.y + 2 * v * u * c[1] + u * u * b.y];
    }
    function focusSet() {
      const f = S.hover || S.sel;
      if (!f) return null;
      const set = new Set([f.id, ...(S.adj.get(f.id) || [])]);
      return { f, set };
    }

    function draw(tms) {
      resize();
      const ctx = canvas.getContext("2d");
      const C = S.colors, k = S.cam.k;
      const t = (tms === undefined ? clock() : tms) / 1000;
      ctx.setTransform(S.dpr, 0, 0, S.dpr, 0, 0);
      ctx.clearRect(0, 0, S.w, S.h);
      const fs = focusSet();
      const dimA = 0.16;
      ctx.save();
      ctx.translate(S.w / 2, S.h / 2); ctx.scale(k, k); ctx.translate(-S.cam.x, -S.cam.y);

      // v5.9 背景点阵（G6 的 grid）：平移、缩放时有参照，图不会像飘在白纸上
      if (k > 0.45) {
        const [x0, y0] = toWorld(0, 0), [x1, y1] = toWorld(S.w, S.h);
        const gap = k < 0.8 ? 80 : 40;
        ctx.fillStyle = css(C.line, S.dark ? 0.9 : 1);
        const dot = 1.1 / k;
        for (let gx = Math.floor(x0 / gap) * gap; gx <= x1; gx += gap) {
          for (let gy = Math.floor(y0 / gap) * gap; gy <= y1; gy += gap) ctx.fillRect(gx - dot, gy - dot, dot * 2, dot * 2);
        }
      }

      // v5.9 圈子的轮廓（G6 的 Bubble Sets / Hull）：同一圈的人和物包在一块平滑的半透明形状里
      if (S.mode === "group") {
        hulls().forEach((h) => {
          const a = fs ? (h.nodes.some((n) => fs.set.has(n.id)) ? 0.6 : 0.25) : 1;
          ctx.fillStyle = css(h.rgb, (S.dark ? 0.13 : 0.085) * a);
          ctx.strokeStyle = css(h.rgb, (S.dark ? 0.42 : 0.32) * a);
          ctx.lineWidth = 1.2 / Math.max(0.6, k);
          smoothPath(ctx, h.pts); ctx.fill(); ctx.stroke();
        });
      }

      // 关系
      S.edges.forEach((e) => {
        if (!e.vis) return;
        const ap = Math.min(e.a.appear, e.b.appear);
        if (ap <= 0) return;
        const on = fs && (e.a === fs.f || e.b === fs.f);
        const hub = e.a.self || e.b.self;
        const hov = S.hoverEdge === e;
        const alpha = (fs ? (on ? 0.95 : dimA * 0.6) : (hov ? 1 : e.pastNow ? 0.3 : hub ? 0.32 : 0.62)) * Math.min(1, ap);
        const col = on || hov ? C.rose : (e.pastNow ? C.mute : C.sub);
        const c = ctrl(e);
        if (!on && !hov && !e.pastNow && !fs && S.mode !== "mood") {
          // v5.9 渐变的线（force-graph 的做法）：从这头的颜色过渡到那头，一眼看出谁和谁连着
          const gr = ctx.createLinearGradient(e.a.x, e.a.y, e.b.x, e.b.y);
          gr.addColorStop(0, css(mix(e.a.rgb || col, C.sub, 0.35), alpha));
          gr.addColorStop(1, css(mix(e.b.rgb || col, C.sub, 0.35), alpha));
          ctx.strokeStyle = gr;
        } else ctx.strokeStyle = css(col, alpha);
        ctx.lineWidth = (on || hov ? 2.2 : e.pastNow ? 1 : 1.4) / Math.max(0.6, k);
        ctx.setLineDash(e.pastNow ? [5 / k, 5 / k] : []);
        ctx.beginPath(); ctx.moveTo(e.a.x, e.a.y); ctx.quadraticCurveTo(c[0], c[1], e.b.x, e.b.y); ctx.stroke();
        ctx.setLineDash([]);
        const le = e.pastNow ? 0 : litK(e);
        if (le > 0 && (!fs || on)) {
          ctx.strokeStyle = css(GOLD, 0.8 * le * Math.min(1, ap));
          ctx.lineWidth = 2.6 / Math.max(0.6, k);
          ctx.beginPath(); ctx.moveTo(e.a.x, e.a.y); ctx.quadraticCurveTo(c[0], c[1], e.b.x, e.b.y); ctx.stroke();
        }
        // 箭头：停在目标的圆边上
        const b = e.b;
        const tx = 2 * (b.x - c[0]), ty = 2 * (b.y - c[1]);
        const tl = Math.hypot(tx, ty) || 1;
        const ux = tx / tl, uy = ty / tl;
        const hx = b.x - ux * (b.r * Math.max(0, b.appear) + 2), hy = b.y - uy * (b.r * Math.max(0, b.appear) + 2);
        const s = 6 / Math.max(0.7, k);
        ctx.fillStyle = css(col, alpha);
        ctx.beginPath(); ctx.moveTo(hx, hy); ctx.lineTo(hx - ux * s - uy * s * 0.55, hy - uy * s + ux * s * 0.55);
        ctx.lineTo(hx - ux * s + uy * s * 0.55, hy - uy * s - ux * s * 0.55); ctx.closePath(); ctx.fill();
        // 流动的光点：现在还成立的关系才有
        if (!reduce && !e.pastNow && ap >= 1 && (!fs || on)) {
          const np = (e.a.heat || e.b.heat) ? 2 : 1;
          for (let i = 0; i < np; i++) {
            const u = ((t * 0.22 + e.seed + i / np) % 1);
            const [px, py] = bez(e.a, c, e.b, u);
            ctx.fillStyle = css(on ? C.rose : (e.a.rgb || C.sub), on ? 0.95 : 0.75);
            ctx.beginPath(); ctx.arc(px, py, (on ? 2.6 : 2) / Math.max(0.7, k), 0, Math.PI * 2); ctx.fill();
          }
        }
      });

      // 人和物
      const order = S.nodes.filter((n) => n.vis && n.appear > 0).sort((a, b) => a.r - b.r);
      order.forEach((n) => {
        const ap = easeOut(Math.min(1, n.appear));
        const r = n.r * ap;
        const dim = fs && !fs.set.has(n.id);
        const alpha = dim ? dimA : (n.live === 0 && n.deg > 0 && !n.self ? 0.6 : 1);
        const lk = n.self ? 0 : litK(n);
        if (lk > 0 && !dim) {
          // v5.15.1.4 刚想起的：发金光（盖过「这一周常提到」的那层光），十分钟里暗下去
          const pulse = reduce ? 0.6 : 0.5 + 0.5 * Math.sin(t * 2.6 + n.seed * 6.28);
          ctx.shadowColor = css(GOLD, 0.55 + 0.4 * lk); ctx.shadowBlur = Math.min(46, (12 + 14 * pulse) * (0.5 + 0.5 * lk) * k);
        } else if (n.heat > 0 && !dim && !reduce) {
          const pulse = 0.5 + 0.5 * Math.sin(t * 2.2 + n.seed * 6.28);
          ctx.shadowColor = css(n.rgb, 0.85); ctx.shadowBlur = Math.min(34, (8 + 10 * pulse + Math.min(10, n.heat * 2)) * k);
        } else if (n.heat > 0 && !dim) {
          ctx.shadowColor = css(n.rgb, 0.7); ctx.shadowBlur = Math.min(24, 10 * k);
        }
        // v5.15.1.4 她刚想起的：外面再铺一圈金色的雾（不带阴影，免得糊成一大片）
        if (lk > 0 && !dim) {
          const sc = ctx.shadowColor, sb = ctx.shadowBlur;
          ctx.shadowBlur = 0; ctx.shadowColor = "transparent";
          const br = reduce ? 1 : 0.8 + 0.2 * Math.sin(t * 2.6 + n.seed * 6.28);
          const R = r + 8 + 14 * lk;
          const gg = ctx.createRadialGradient(n.x, n.y, r * 0.9, n.x, n.y, R);
          gg.addColorStop(0, css(GOLD, (S.dark ? 0.55 : 0.45) * lk * br));
          gg.addColorStop(1, css(GOLD, 0));
          ctx.fillStyle = gg;
          ctx.beginPath(); ctx.arc(n.x, n.y, R, 0, Math.PI * 2); ctx.fill();
          ctx.shadowColor = sc; ctx.shadowBlur = sb;
        }
        // v5.9 光晕（ipysigma 的 halo）：记得的事越多，外面那圈越明显
        if (!dim && !n.self && (n.n || 0) >= 3) {
          ctx.fillStyle = css(n.rgb, (S.dark ? 0.2 : 0.14) * Math.min(1, ap));
          ctx.beginPath(); ctx.arc(n.x, n.y, r + 3.5 + Math.min(5, (n.n || 0) * 0.4), 0, Math.PI * 2); ctx.fill();
        }
        // 立体一点：中间亮、边上深
        const lit = mix(n.rgb, [255, 255, 255], S.dark ? 0.22 : 0.38);
        const sg = ctx.createRadialGradient(n.x - r * 0.35, n.y - r * 0.4, r * 0.1, n.x, n.y, r);
        sg.addColorStop(0, css(lit, alpha)); sg.addColorStop(1, css(n.rgb, alpha));
        ctx.fillStyle = sg;
        ctx.beginPath(); ctx.arc(n.x, n.y, r, 0, Math.PI * 2); ctx.fill();
        ctx.shadowBlur = 0; ctx.shadowColor = "transparent";
        ctx.lineWidth = 2 / Math.max(0.7, k);
        ctx.strokeStyle = css(C.bg, dim ? 0.3 : 0.95);
        ctx.stroke();
        // 图标（够大才画）
        const icon = n.self ? "" : TYPE_ICON[n.type];
        if (icon && r * k >= 11 && !dim) {
          ctx.save();
          ctx.fillStyle = css([255, 255, 255], 0.92);
          ctx.font = `600 ${Math.round(r * 0.95)}px ${tok("--page-font") || "sans-serif"}`;
          ctx.textAlign = "center"; ctx.textBaseline = "middle";
          ctx.fillText(icon, n.x, n.y + r * 0.05);
          ctx.restore();
        }
        // 这一天里新认识的：一圈圈往外扩的水波
        if (n.fresh && !dim && !reduce && ap >= 1) {
          for (let w = 0; w < 2; w++) {
            const u = ((t * 0.45 + w * 0.5 + n.seed) % 1);
            ctx.strokeStyle = css(C.rose, 0.55 * (1 - u));
            ctx.lineWidth = 1.6 / Math.max(0.7, k);
            ctx.beginPath(); ctx.arc(n.x, n.y, r + 3 + u * 16, 0, Math.PI * 2); ctx.stroke();
          }
        }
        if (lk > 0 && !dim) {
          ctx.strokeStyle = css(GOLD, 0.95 * lk); ctx.lineWidth = 2 / Math.max(0.7, k);
          ctx.beginPath(); ctx.arc(n.x, n.y, r + 3.5, 0, Math.PI * 2); ctx.stroke();
        }
        if (n.self) {
          ctx.strokeStyle = css(C.rose, alpha); ctx.lineWidth = 2.2 / Math.max(0.7, k);
          ctx.beginPath(); ctx.arc(n.x, n.y, r + 5, 0, Math.PI * 2); ctx.stroke();
        }
        if (n === S.sel || n === S.hover) {
          ctx.strokeStyle = css(C.rose, 0.9); ctx.lineWidth = 2 / Math.max(0.7, k);
          ctx.beginPath(); ctx.arc(n.x, n.y, r + (n.self ? 9 : 4), 0, Math.PI * 2); ctx.stroke();
        }
      });
      drawComets(ctx, tms === undefined ? clock() : tms, k);
      ctx.restore();

      // 名字（屏幕坐标里画，缩放时字不糊；放不下就不画，挤在一起的只留大的）
      // 点本身也算占了位置：名字不压在别的点上
      const placed = S.nodes.filter((n) => n.vis && n.appear > 0.6).map((n) => {
        const [sx, sy] = toScreen(n.x, n.y); const rr = n.r * S.cam.k + 2;
        return [sx - rr, sy - rr, sx + rr, sy + rr, n];
      });
      const want = S.nodes.filter((n) => n.vis && n.appear > 0.6).map((n) => {
        const pri = (fs && fs.set.has(n.id) ? 100 : 0) + (n === S.sel || n === S.hover ? 200 : 0) + (n.self ? 50 : 0) + n.r;
        return { n, pri };
      }).sort((a, b) => b.pri - a.pri);
      ctx.textBaseline = "top";
      want.forEach(({ n, pri }, i) => {
        if (fs && !fs.set.has(n.id)) return;
        // v5.9 名字随缩放淡入（Obsidian 的 text fade threshold），不是一下子全冒出来
        let la = 1;
        if (pri < 100 && !(k >= 1.05 || i < 14)) la = Math.max(0, Math.min(1, (n.r * k - 6) / 5));
        if (la < 0.05) return;
        const [sx, sy] = toScreen(n.x, n.y);
        const big = n.self || n === S.sel || n === S.hover;
        ctx.font = `${big ? 600 : 500} ${big ? 13 : 12}px ${tok("--page-font") || "sans-serif"}`;
        const label = n.self ? n.id : n.id;
        const tw = ctx.measureText(label).width;
        const x = sx - tw / 2, y = sy + n.r * k * Math.min(1, n.appear) + (n.self ? 9 : 4);
        const box = [x - 3, y - 1, x + tw + 3, y + 16];
        if (box[2] < 0 || box[0] > S.w || box[1] > S.h || box[3] < 0) return;
        if (pri < 200 && placed.some((p) => p[4] !== n && !(box[2] < p[0] || box[0] > p[2] || box[3] < p[1] || box[1] > p[3]))) return;
        placed.push(box);
        ctx.globalAlpha = la;
        ctx.lineWidth = S.dark ? 2.2 : 3; ctx.strokeStyle = css(C.bg, S.dark ? 0.8 : 0.92); ctx.lineJoin = "round";
        ctx.strokeText(label, x, y);
        ctx.fillStyle = css(big ? C.ink : C.sub, 1);
        ctx.fillText(label, x, y);
        let bx = x + tw + 5;
        if (n.fresh && la > 0.5) {
          ctx.font = `600 10px ${tok("--page-font") || "sans-serif"}`;
          const bw2 = ctx.measureText("新").width + 8;
          ctx.fillStyle = css(C.rose, 0.9); roundRect(ctx, bx, y + 1, bw2, 14, 7); ctx.fill();
          ctx.fillStyle = css([255, 255, 255], 1); ctx.fillText("新", bx + 4, y + 2);
          bx += bw2 + 4;
        }
        const lkl = n.self ? 0 : litK(n);
        if (lkl > 0.15 && la > 0.5) {
          ctx.font = `600 10px ${tok("--page-font") || "sans-serif"}`;
          const bw3 = ctx.measureText("想起").width + 8;
          ctx.fillStyle = css(GOLD, 0.35 + 0.6 * lkl); roundRect(ctx, bx, y + 1, bw3, 14, 7); ctx.fill();
          ctx.fillStyle = css([74, 52, 8], 1); ctx.fillText("想起", bx + 4, y + 2);
        }
        ctx.globalAlpha = 1;
      });

      // v5.9 圈子的名字：写在轮廓上沿，缩得比较小、一眼看全局时才写
      if (S.mode === "group" && !fs && k < 1.6) {
        ctx.font = `600 11px ${tok("--page-font") || "sans-serif"}`;
        ctx.textBaseline = "bottom";
        hulls().forEach((h) => {
          if (h.nodes.length < 3) return;
          const [sx, sy] = toScreen(h.cx, h.top);
          const txt = h.label;
          const tw = ctx.measureText(txt).width;
          ctx.lineWidth = 3; ctx.lineJoin = "round"; ctx.strokeStyle = css(C.panel, 0.9);
          ctx.strokeText(txt, sx - tw / 2, sy - 4);
          ctx.fillStyle = css(h.rgb, S.dark ? 0.9 : 0.8);
          ctx.fillText(txt, sx - tw / 2, sy - 4);
        });
      }

      // 关系的字：只在看某个点的时候显示它的那几条
      if (fs) {
        ctx.font = `500 11px ${tok("--page-font") || "sans-serif"}`;
        ctx.textBaseline = "middle";
        S.edges.forEach((e) => {
          if (!e.vis || !(e.a === fs.f || e.b === fs.f) || !e.rel) return;
          const c = ctrl(e);
          const [mx, my] = bez(e.a, c, e.b, 0.5);
          const [sx, sy] = toScreen(mx, my);
          const txt = e.rel + (e.pastNow ? "（以前）" : "");
          const tw = ctx.measureText(txt).width;
          ctx.fillStyle = css(C.bg, 0.92);
          roundRect(ctx, sx - tw / 2 - 6, sy - 9, tw + 12, 18, 9); ctx.fill();
          ctx.strokeStyle = css(e.pastNow ? C.line : C.rose, e.pastNow ? 1 : 0.5); ctx.lineWidth = 1; ctx.stroke();
          ctx.fillStyle = css(e.pastNow ? C.mute : C.ink, 1);
          ctx.fillText(txt, sx - tw / 2, sy);
        });
      }

      // 悬停的小卡片
      if (S.hover && S.mouse) {
        const n = S.hover;
        const lines = [n.id];
        if (!n.self) {
          lines.push(n.n ? `记得 ${n.n} 件跟它有关的事` : "还没有直接提到它的记忆");
          if (n.last && n.n) lines.push("最近一次：" + ago(n.last, S.now));
          if (n.mood !== null && n.mood !== undefined && n.moods) lines.push(n.mood > 0.15 ? "提起它时，多半是开心的" : n.mood < -0.15 ? "提起它时，多半在担心或难过" : "提起它时，心情说不好");
          if (n.heat) lines.push(`这一周提了 ${n.heat} 次`);
          if (litK(n) > 0) lines.push(`刚想起它（${ago(n.lit, nowS())}）`);
        }
        ctx.font = `500 12px ${tok("--page-font") || "sans-serif"}`;
        const wmax = Math.max(...lines.map((l) => ctx.measureText(l).width));
        const bw = wmax + 20, bh = lines.length * 18 + 12;
        // 固定在左上角，不挡住它的邻居；点在左上角时挪到右上角
        let bx = 12, by = 12;
        const [hx, hy] = toScreen(n.x, n.y);
        if (hx < bw + 40 && hy < bh + 40) bx = S.w - bw - 12;
        ctx.fillStyle = css(C.bg, 0.97); ctx.strokeStyle = css(C.line, 1); ctx.lineWidth = 1;
        roundRect(ctx, bx, by, bw, bh, 8); ctx.fill(); ctx.stroke();
        ctx.textBaseline = "top";
        lines.forEach((l, i) => {
          ctx.font = `${i === 0 ? 600 : 400} ${i === 0 ? 13 : 12}px ${tok("--page-font") || "sans-serif"}`;
          ctx.fillStyle = css(i === 0 ? C.ink : C.sub, 1);
          ctx.fillText(l, bx + 10, by + 7 + i * 18);
        });
      }
      // v5.9 悬停在一条线上：这条关系是什么、从什么时候起（Graphiti 的时间）
      if (S.hoverEdge && !S.hover && S.mouse) {
        const e = S.hoverEdge;
        const day = (ts) => { const d = new Date(ts * 1000); return `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日`; };
        const lines = [`${e.a.id} ${e.rel || "—"} ${e.b.id}`];
        if (e.from) lines.push((e.pastNow ? "从 " : "") + day(e.from) + (e.pastNow ? "" : " 起"));
        if (e.pastNow && e.to) lines.push("到 " + day(e.to) + " 为止（已经过去了）");
        else if (!e.pastNow) lines.push("现在还成立");
        tipCard(ctx, lines, S.mouse[0] + 14, S.mouse[1] + 14);
      }
      drawMini(ctx);
      S.lastDraw = t;
    }

    // ── v5.15.1.4 想起时的那道光：沿着「他」到它的那条关系飞过去（没有直连就画一道弧），拖一条尾巴，到了炸开一圈
    function cometPath(cm) {
      const a = cm.a, b = cm.b;
      const e = S.edges.find((x) => x.vis && ((x.a === a && x.b === b) || (x.a === b && x.b === a)));
      if (e) return [a, ctrl(e), b];
      const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2, dx = b.x - a.x, dy = b.y - a.y;
      const s = (b.seed > 0.5 ? 1 : -1) * 0.28;
      return [a, [mx - dy * s, my + dx * s], b];
    }
    function drawComets(ctx, tms, k) {
      if (reduce) { S.comets = []; S.bursts = []; return; }
      const keep = [];
      S.comets.forEach((cm) => {
        if (!cm.b.vis || !cm.a.vis) return;
        if (cm.t0 === null) cm.t0 = tms + (cm.delay || 0);
        const u = (tms - cm.t0) / cm.dur;
        if (u < 0) { keep.push(cm); return; }
        if (u >= 1) { S.bursts.push({ n: cm.b, t0: tms }); return; }
        keep.push(cm);
        const [p0, c, p1] = cometPath(cm);
        const ease = (x) => (x < 0.5 ? 2 * x * x : 1 - Math.pow(-2 * x + 2, 2) / 2);
        const pos = (v) => { v = Math.max(0, Math.min(1, v)); const w = 1 - v;
          return [w * w * p0.x + 2 * w * v * c[0] + v * v * p1.x, w * w * p0.y + 2 * w * v * c[1] + v * v * p1.y]; };
        const head = ease(u);
        const prev = ctx.globalCompositeOperation;
        if (S.dark) ctx.globalCompositeOperation = "lighter";
        for (let i = 14; i >= 0; i--) {
          const [px, py] = pos(head - i * 0.022);
          const f = 1 - i / 15;
          ctx.fillStyle = css(GOLD, 0.85 * f * f);
          ctx.beginPath(); ctx.arc(px, py, (1.2 + 3.4 * f) / Math.max(0.7, k), 0, Math.PI * 2); ctx.fill();
        }
        const [hx, hy] = pos(head);
        const hg = ctx.createRadialGradient(hx, hy, 0, hx, hy, 14 / Math.max(0.7, k));
        hg.addColorStop(0, css([255, 244, 214], 0.95)); hg.addColorStop(0.35, css(GOLD, 0.6)); hg.addColorStop(1, css(GOLD, 0));
        ctx.fillStyle = hg;
        ctx.beginPath(); ctx.arc(hx, hy, 14 / Math.max(0.7, k), 0, Math.PI * 2); ctx.fill();
        ctx.globalCompositeOperation = prev;
      });
      S.comets = keep;
      S.bursts = S.bursts.filter((bu) => {
        const u = (tms - bu.t0) / 900;
        if (u >= 1 || !bu.n.vis) return false;
        const n = bu.n;
        for (let w = 0; w < 2; w++) {
          const v = Math.max(0, u - w * 0.18);
          if (v <= 0) continue;
          ctx.strokeStyle = css(GOLD, 0.85 * (1 - v));
          ctx.lineWidth = (2.4 - w) / Math.max(0.7, k);
          ctx.beginPath(); ctx.arc(n.x, n.y, n.r + 4 + v * 30, 0, Math.PI * 2); ctx.stroke();
        }
        return true;
      });
    }

    // ── v5.9 圈子轮廓：每个节点四周取 14 个点，求凸包，再用 Catmull-Rom 磨圆（Bubble Sets 的简化版）
    function hulls() {
      if (S.hullAt === S.frame) return S.hulls;
      S.hullAt = S.frame;
      const by = new Map();
      S.nodes.forEach((n) => {
        if (!n.vis || n.group <= 0 || n.appear <= 0.2) return;
        if (!by.has(n.group)) by.set(n.group, []);
        by.get(n.group).push(n);
      });
      const out = [];
      by.forEach((ns, gid) => {
        const pts = [];
        ns.forEach((n) => {
          const R = n.r * Math.min(1, n.appear) + 16;
          for (let i = 0; i < 14; i++) { const a = (i / 14) * Math.PI * 2; pts.push([n.x + Math.cos(a) * R, n.y + Math.sin(a) * R]); }
        });
        const hull = convex(pts);
        const big = ns.slice().sort((a, b) => (b.n || 0) - (a.n || 0))[0];
        let top = Infinity, cx = 0;
        hull.forEach((p) => { if (p[1] < top) top = p[1]; cx += p[0]; });
        out.push({ gid, nodes: ns, pts: hull, rgb: rgb(PALETTE[(gid - 1) % PALETTE.length]), cx: cx / hull.length, top,
                   label: big.id + " 那一圈" });
      });
      S.hulls = out;
      return out;
    }
    function convex(P) {
      P = P.slice().sort((a, b) => a[0] - b[0] || a[1] - b[1]);
      if (P.length < 3) return P;
      const cr = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
      const lo = [], up = [];
      for (const p of P) { while (lo.length >= 2 && cr(lo[lo.length - 2], lo[lo.length - 1], p) <= 0) lo.pop(); lo.push(p); }
      for (let i = P.length - 1; i >= 0; i--) { const p = P[i]; while (up.length >= 2 && cr(up[up.length - 2], up[up.length - 1], p) <= 0) up.pop(); up.push(p); }
      return lo.slice(0, -1).concat(up.slice(0, -1));
    }
    function smoothPath(ctx, pts) {
      const n = pts.length;
      ctx.beginPath();
      if (n < 3) return;
      ctx.moveTo((pts[0][0] + pts[1][0]) / 2, (pts[0][1] + pts[1][1]) / 2);
      for (let i = 1; i <= n; i++) {
        const p = pts[i % n], q = pts[(i + 1) % n];
        ctx.quadraticCurveTo(p[0], p[1], (p[0] + q[0]) / 2, (p[1] + q[1]) / 2);
      }
      ctx.closePath();
    }
    function tipCard(ctx, lines, x, y) {
      const C = S.colors;
      ctx.font = `500 12px ${tok("--page-font") || "sans-serif"}`;
      const bw = Math.max(...lines.map((l) => ctx.measureText(l).width)) + 20, bh = lines.length * 18 + 12;
      x = Math.min(x, S.w - bw - 8); y = Math.min(y, S.h - bh - 8);
      ctx.fillStyle = css(C.bg, 0.97); ctx.strokeStyle = css(C.line, 1); ctx.lineWidth = 1;
      roundRect(ctx, x, y, bw, bh, 8); ctx.fill(); ctx.stroke();
      ctx.textBaseline = "top";
      lines.forEach((l, i) => {
        ctx.font = `${i === 0 ? 600 : 400} ${i === 0 ? 13 : 12}px ${tok("--page-font") || "sans-serif"}`;
        ctx.fillStyle = css(i === 0 ? C.ink : C.sub, 1);
        ctx.fillText(l, x + 10, y + 7 + i * 18);
      });
    }

    // ── v5.9 小地图（G6 的 minimap）：图比窗口大的时候，右下角一张缩略图，框出现在看的地方；点、拖它就能跳过去
    function drawMini(ctx) {
      S.mini = null;
      const ns = S.nodes.filter((n) => n.vis && n.appear > 0);
      if (ns.length < 6 || S.w < 420) return;
      let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
      ns.forEach((n) => { x0 = Math.min(x0, n.x - n.r); y0 = Math.min(y0, n.y - n.r); x1 = Math.max(x1, n.x + n.r); y1 = Math.max(y1, n.y + n.r); });
      const [vx0, vy0] = toWorld(0, 0), [vx1, vy1] = toWorld(S.w, S.h);
      if (vx0 <= x0 && vy0 <= y0 && vx1 >= x1 && vy1 >= y1) return;      // 全都看得见：不需要
      const C = S.colors;
      const W = 150, H = 100, m = 12;
      const bx = S.w - W - m, by = S.h - H - m - 22;
      const ux0 = Math.min(x0, vx0), uy0 = Math.min(y0, vy0), ux1 = Math.max(x1, vx1), uy1 = Math.max(y1, vy1);
      const sc = Math.min((W - 12) / Math.max(1, ux1 - ux0), (H - 12) / Math.max(1, uy1 - uy0));
      const ox = bx + (W - (ux1 - ux0) * sc) / 2 - ux0 * sc, oy = by + (H - (uy1 - uy0) * sc) / 2 - uy0 * sc;
      ctx.fillStyle = css(C.bg, 0.9); ctx.strokeStyle = css(C.line, 1); ctx.lineWidth = 1;
      roundRect(ctx, bx, by, W, H, 8); ctx.fill(); ctx.stroke();
      ns.forEach((n) => {
        ctx.fillStyle = css(n.rgb, 0.85);
        ctx.beginPath(); ctx.arc(ox + n.x * sc, oy + n.y * sc, Math.max(1.2, n.r * sc), 0, Math.PI * 2); ctx.fill();
      });
      ctx.strokeStyle = css(C.rose, 0.9); ctx.lineWidth = 1.5;
      ctx.strokeRect(ox + vx0 * sc, oy + vy0 * sc, (vx1 - vx0) * sc, (vy1 - vy0) * sc);
      S.mini = { bx, by, W, H, ox, oy, sc };
    }
    function inMini(p) { const M = S.mini; return M && p[0] >= M.bx && p[0] <= M.bx + M.W && p[1] >= M.by && p[1] <= M.by + M.H; }
    function miniJump(p) {
      const M = S.mini; if (!M) return;
      S.cam.x = (p[0] - M.ox) / M.sc; S.cam.y = (p[1] - M.oy) / M.sc; S.camT = null; wake();
    }
    function hitEdge(sx, sy) {
      let best = null, bd = 7;
      S.edges.forEach((e) => {
        if (!e.vis || Math.min(e.a.appear, e.b.appear) < 1) return;
        const c = ctrl(e);
        for (let i = 1; i < 12; i++) {
          const [wx, wy] = bez(e.a, c, e.b, i / 12);
          const [px, py] = toScreen(wx, wy);
          const d = Math.hypot(px - sx, py - sy);
          if (d < bd) { bd = d; best = e; }
        }
      });
      return best;
    }
    function easeOut(x) { return x <= 0 ? 0 : 1 - Math.pow(1 - x, 3); }
    function roundRect(ctx, x, y, w, h, r) {
      ctx.beginPath(); ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r);
      ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath();
    }

    // ── 主循环：有东西在动才画；只剩光点在流动时降到每秒 30 帧；页面藏起来就不画
    function busy() {
      return S.alpha > 0 || S.camT || S.drag || S.play || S.nodes.some((n) => n.vis && n.appear < 1);
    }
    function frame(ts) {
      S.frame++;
      if (S.frame % 120 === 0) { theme(); S.nodes.forEach((n) => { n.rgb = colorOf(n); }); }
      const hidden = root.document && root.document.hidden;
      if (S.play) stepPlay(ts);
      if (S.alpha > 0) { tick(); if (S.alpha === 0 && S.time === null) saveHome(); }
      S.nodes.forEach((n) => { if (n.vis && n.appear < 1) n.appear = Math.min(1, n.appear + (reduce ? 1 : 0.06)); });
      if (S.camT) {
        const c = S.cam, g = S.camT;
        c.x += (g.x - c.x) * 0.16; c.y += (g.y - c.y) * 0.16; c.k += (g.k - c.k) * 0.16;
        if (Math.abs(g.x - c.x) < 0.3 && Math.abs(g.y - c.y) < 0.3 && Math.abs(g.k - c.k) < 0.002) { S.cam = Object.assign({}, g); S.camT = null; }
      }
      const b = busy();
      const flowing = !reduce && (S.edges.some((e) => e.vis && !e.pastNow) || S.nodes.some((n) => n.vis && (n.fresh || litK(n) > 0))
        || S.comets.length > 0 || S.bursts.length > 0);
      if (!hidden && (b || !flowing || ts - (S.lastDraw * 1000 || 0) > 30)) draw(ts);
      if (!S.dead && (b || flowing)) raf(frame); else S.running = false;
    }
    function wake() {
      if (S.running || S.dead) return;
      S.running = true;
      raf(frame);
    }

    // ── 回放：从第一次提到某个人开始，十几秒里看着图谱一点点长出来
    function play(sec) {
      if (!S.range) return;
      S.play = { t0: null, dur: (sec || 14) * 1000 };
      setTime(S.range.min);
      wake();
    }
    function stop(live) {
      S.play = null;
      if (live) setTime(null);
    }
    function stepPlay(ts) {
      const p = S.play;
      if (p.t0 === null) p.t0 = ts;
      const u = Math.min(1, (ts - p.t0) / p.dur);
      const T = S.range.min + (S.range.max - S.range.min) * u;
      setTime(u >= 1 ? null : T);
      if (opts.onTime) opts.onTime(u >= 1 ? null : T);
      if (u >= 1) S.play = null;
    }

    // ── 交互：滚轮缩放（以指针为中心）、拖空白处平移、拖点挪开、双指缩放、点一下选中
    function hit(sx, sy) {
      const [wx, wy] = toWorld(sx, sy);
      let best = null, bd = Infinity;
      S.nodes.forEach((n) => {
        if (!n.vis || n.appear <= 0) return;
        const d = Math.hypot(n.x - wx, n.y - wy);
        if (d <= n.r + 5 / S.cam.k && d < bd) { best = n; bd = d; }
      });
      return best;
    }
    function local(ev) { const r = canvas.getBoundingClientRect(); return [ev.clientX - r.left, ev.clientY - r.top]; }
    const on = (type, fn, o) => { if (canvas.addEventListener) canvas.addEventListener(type, fn, o); };
    on("pointerdown", (ev) => {
      if (canvas.setPointerCapture) { try { canvas.setPointerCapture(ev.pointerId); } catch (_) { /* 无所谓 */ } }
      const p = local(ev);
      if (inMini(p)) { S.miniDrag = true; miniJump(p); return; }
      S.pointers.set(ev.pointerId, p);
      S.moved = false;
      if (S.pointers.size === 2) {
        const [a, b] = [...S.pointers.values()];
        S.pinch = { d: Math.hypot(a[0] - b[0], a[1] - b[1]), k: S.cam.k, mid: [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2] };
        if (S.drag) { S.drag.fixed = false; S.drag = null; }
        S.pan = null;
        return;
      }
      const n = hit(p[0], p[1]);
      if (n) { S.drag = n; n.fixed = true; S.alpha = Math.max(S.alpha, 0.3); if (canvas.classList) canvas.classList.add("dragging"); }
      else S.pan = { p, cam: Object.assign({}, S.cam) };
      S.camT = null;
      wake();
    });
    on("pointermove", (ev) => {
      const p = local(ev);
      S.mouse = p;
      if (S.miniDrag) { miniJump(p); return; }
      if (S.pointers.has(ev.pointerId)) {
        const q = S.pointers.get(ev.pointerId);
        if (Math.hypot(p[0] - q[0], p[1] - q[1]) > 3) S.moved = true;
        S.pointers.set(ev.pointerId, p);
      }
      if (S.pinch && S.pointers.size === 2) {
        const [a, b] = [...S.pointers.values()];
        const d = Math.hypot(a[0] - b[0], a[1] - b[1]);
        const target = Math.max(0.25, Math.min(4, S.pinch.k * d / Math.max(10, S.pinch.d)));
        zoomAt(S.pinch.mid[0], S.pinch.mid[1], target / S.cam.k);
        return;
      }
      if (S.drag) {
        const [wx, wy] = toWorld(p[0], p[1]);
        S.drag.x = wx; S.drag.y = wy; S.alpha = Math.max(S.alpha, 0.25);
        wake(); return;
      }
      if (S.pan) {
        S.cam.x = S.pan.cam.x - (p[0] - S.pan.p[0]) / S.cam.k;
        S.cam.y = S.pan.cam.y - (p[1] - S.pan.p[1]) / S.cam.k;
        wake(); return;
      }
      const n = hit(p[0], p[1]);
      const he = n || inMini(p) ? null : hitEdge(p[0], p[1]);
      if (n !== S.hover) { S.hover = n; if (opts.onHover) opts.onHover(n ? n.id : null); }
      S.hoverEdge = he;
      if (canvas.style) canvas.style.cursor = n || he ? "pointer" : inMini(p) ? "crosshair" : "grab";
      wake();
    });
    const up = (ev) => {
      if (S.miniDrag) { S.miniDrag = false; return; }
      S.pointers.delete(ev.pointerId);
      if (S.pointers.size < 2) S.pinch = null;
      if (S.drag) {
        const n = S.drag;
        n.fixed = false; S.drag = null;
        if (canvas.classList) canvas.classList.remove("dragging");
        if (!S.moved) { S.sel = S.sel === n ? null : n; if (opts.onPick) opts.onPick(S.sel ? n.id : null); relocal(); }
      } else if (S.pan && !S.moved) {
        S.sel = null; if (opts.onPick) opts.onPick(null); relocal();
      }
      S.pan = null;
      wake();
    };
    on("pointerup", up); on("pointercancel", up);
    on("pointerleave", () => { S.miniDrag = false; if (!S.drag && !S.pan) { S.hover = null; S.hoverEdge = null; S.mouse = null; wake(); } });
    // 局部图谱跟着选中的名字变
    function relocal() {
      if (!S.local) return;
      apply();
      S.alpha = Math.max(S.alpha, 0.35);
      fit(false);
    }
    on("wheel", (ev) => { ev.preventDefault(); const p = local(ev); zoomAt(p[0], p[1], Math.exp(-ev.deltaY * 0.0015)); }, { passive: false });
    on("dblclick", (ev) => { const p = local(ev); if (!hit(p[0], p[1])) fit(); });
    on("keydown", (ev) => {
      const step = 60 / S.cam.k;
      if (ev.key === "+" || ev.key === "=") zoomAt(S.w / 2, S.h / 2, 1.25);
      else if (ev.key === "-") zoomAt(S.w / 2, S.h / 2, 0.8);
      else if (ev.key === "0") fit();
      else if (ev.key === "ArrowLeft") S.cam.x -= step;
      else if (ev.key === "ArrowRight") S.cam.x += step;
      else if (ev.key === "ArrowUp") S.cam.y -= step;
      else if (ev.key === "ArrowDown") S.cam.y += step;
      else if (ev.key === "Escape") { S.sel = null; if (opts.onPick) opts.onPick(null); relocal(); }
      else return;
      ev.preventDefault(); wake();
    });
    let ro = null;
    if (root.ResizeObserver) { ro = new root.ResizeObserver(() => wake()); ro.observe(canvas); }

    return {
      setYou: (y) => { S.you = y || "他"; }, setData, setMode, setTime, legend, focus, find, fit: () => fit(false), play, stop,
      playing: () => !!S.play, range: () => S.range, zoom: (f) => zoomAt(S.w / 2, S.h / 2, f),
      refreshTheme: () => { theme(); S.nodes.forEach((n) => { n.rgb = colorOf(n); }); wake(); },
      select: (name) => { S.sel = name ? S.by.get(name) || null : null; relocal(); wake(); },
      // v5.9
      setLocal: (d) => { S.local = Math.max(0, Math.min(3, +d || 0)); apply(); S.alpha = Math.max(S.alpha, 0.35); fit(false); },
      setShowPast: (on) => { S.showPast = !!on; apply(); S.alpha = Math.max(S.alpha, 0.2); wake(); },
      selected: () => (S.sel ? S.sel.id : null),
      counts: () => ({ nodes: S.nodes.filter((n) => n.vis).length, edges: S.edges.filter((e) => e.vis).length,
                       fresh: S.nodes.filter((n) => n.fresh).length,
                       lit: S.nodes.filter((n) => !n.self && litK(n) > 0).length, hidden: S.nodes.filter((n) => n.cut).length }),
      // v5.15.1.4
      setMinN: (v) => { S.minN = Math.max(1, +v || 1); apply(); S.alpha = Math.max(S.alpha, 0.3); wake(); },
      recall: (names) => {         // 预览、测试用：现在就让这几个亮起来
        const ts = nowS();
        (names || []).forEach((nm) => { const n = S.by.get(nm); if (n) { n.lit = ts; } });
        const src = selfNode();
        (names || []).forEach((nm, i) => { const n = S.by.get(nm); if (n && src && n !== src && !reduce) S.comets.push({ a: src, b: n, t0: null, dur: 1300 + i * 160, delay: i * 220 }); S.litSeen.set(nm, ts); });
        wake();
      },
      hover: (name) => { S.hover = name ? S.by.get(name) || null : null; wake(); },
      step: (n) => { for (let i = 0; i < (n || 1); i++) tick(); }, draw, state: S,
      destroy: () => { S.dead = true; S.play = null; if (ro) ro.disconnect(); },
    };
  }

  root.SBGraph = { create, version: "5.15.1.4" };
})(typeof window !== "undefined" ? window : globalThis);
