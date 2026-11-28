// 她的心 · 记忆实时脑图（v5.16）。没有第三方库，离线可用；普通脚本，挂在 window.SBBrain 上。
// 样子照 BigFatFish（y083245/dsh-memory-brain）的 /brain：一颗会慢慢转的星点大脑，十三个脑区，
// 每个光点是一条真实的记忆，她每用到一块，对应的脑区和光点就亮，光沿着脑区之间的通路跑过去。
// 代码是照这个样子自己写的，没有用它的代码；脑区换成了这个插件自己的模块。只看现在，不做回放。
(function (root) {
  "use strict";
  const TAU = Math.PI * 2;

  // ── 十三个脑区：位置（x 左右、y 上下、z 前后）、大小、颜色，以及它对应插件里的哪几样
  const REGIONS = [
    { id: "input", name: "听·收消息", color: "#b3a6ff", c: [-235, -245, 85], r: [80, 48, 60], fill: 32,
      desc: "他发来的每句话先到这里：记进这段对话的原话，在本地判断值不值得记，再交给她。",
      fns: [{ name: "收到他的话", desc: "每轮先感受、再拼注入；访客说的话不进主人的记忆。", src: "main.py · inject_self_block" },
            { name: "值不值得记", desc: "说到他自己、身边的人、计划、喜好、发生了什么，算一件值得记的事；攒够才整理。", src: "textutil.py · memorable" },
            { name: "最近原话", desc: "每段对话各存各的，她说过的话下一轮还看得到。", src: "main.py · recent" }] },
    { id: "self", name: "自我", color: "#e3a7ff", c: [-345, -115, -65], r: [84, 70, 70], fill: 34,
      desc: "她是谁：self.md 每轮常驻，她自己随口说过的事（喜欢什么、怕什么、老家在哪）记下来，别跟自己打架。",
      fns: [{ name: "人设常驻", desc: "self.md 每轮都在，压缩碰不到。", src: "main.py · _build" },
            { name: "她说过的", desc: "说了相反的就当她变了，旧的作废。", src: "selfmem.py" },
            { name: "结尾提醒", desc: "每隔几轮在最后补一句很短的「我是谁」。", src: "persona.py · anchor" }] },
    { id: "guard", name: "把关", color: "#ff6fae", c: [-440, 45, 60], r: [56, 68, 55], fill: 28,
      desc: "发出去之前看一眼：出戏的话照她的口气改回来，告别时去掉挽留，去掉客服腔和列点，认真问时不说自己是真人。",
      fns: [{ name: "出戏改写", desc: "她说自己是 AI / 语言模型时，交给后台模型照她的设定改一句。", src: "main.py · _rewrite_ooc" },
            { name: "发前整理", desc: "去挽留、去「我是真人」、去客服腔，按规则改，不调模型。", src: "main.py · _send_fix" },
            { name: "回复把关", desc: "去套话、禁用词、加粗和标题；她决定不接话就不发。", src: "style.py · guard" }] },
    { id: "working", name: "我心里", color: "#ff9bd0", c: [-300, 170, 130], r: [70, 55, 55], fill: 30,
      desc: "这一轮放进她心里的那块：心情、关于他、想起来的、约定、日子、称呼、雷区，超了预算从最不要紧的开始丢。",
      fns: [{ name: "拼「我心里」", desc: "按要紧程度排好，第一人称写成一段。", src: "main.py · _mind_items_sync" },
            { name: "分区限字", desc: "「关于他」「想起来的」各自有上限，再按总预算裁。", src: "persona.py · cap_groups", params: [["总预算", "memory_budget"]] },
            { name: "关于他", desc: "不看这句说什么，每轮都带着他最要紧的几条。", src: "store_extra.py · about" }] },
    { id: "hippo", name: "海马体·写入", color: "#33e3b5", c: [-95, -50, 70], r: [72, 55, 60], fill: 30,
      desc: "把发生的事写下来：后台整理一段对话，新增 / 更新 / 作废，顺带抽出人物关系、约定和纪念日；手动记、她自己记的也从这里进。",
      fns: [{ name: "自动整理", desc: "一次调用做完：记什么、改什么、作废什么。", src: "brain.py · extract" },
            { name: "防编造", desc: "原话里没有的人名、数字、日期不收。", src: "brain.py · ground_ops" },
            { name: "记一条", desc: "/记忆 记、面板、她用工具记的都算。", src: "store.py · add" }] },
    { id: "graph", name: "神经图谱", color: "#5af2ff", c: [-150, -130, -215], r: [118, 100, 95], fill: 0,
      desc: "记忆里提到的人、宠物、地点、东西是节点，它们之间的关系是线。他绕着说（「我家猫」）时，顺着它找到小橘。",
      fns: [{ name: "人和物", desc: "记忆写进来时自动挂上提到的人和物。", src: "store_extra.py · entities" },
            { name: "关系", desc: "单值关系（住在、在…工作）有了新说法，旧的自动失效。", src: "store_extra.py · relation_add" },
            { name: "补图谱", desc: "还没进图谱的记忆分批补关系。", src: "main.py · _graph_backfill" }] },
    { id: "ltm", name: "长期记忆库", color: "#ffb35c", c: [40, 195, -10], r: [255, 118, 175], fill: 0,
      desc: "她记得的每一件事：按种类分扇区，越新越靠里；暗的是快淡忘了的，越重要越亮。", fns: [] },
    { id: "core", name: "中枢·检索", color: "#ffe57a", c: [30, -262, 0], r: [92, 45, 70], fill: 40,
      desc: "每轮按他这句话翻记忆：全文、向量、人和物几路一起找，过门槛、去重复，最多放几条。他问「还记得…吗」时翻得更深。",
      fns: [{ name: "几路合并", desc: "全文、意思相近、同一个人 / 物、前几句提到的，各自排名再合并。", src: "store.py · search" },
            { name: "门槛", desc: "不够相关的不放，意思重复的往后排。", src: "store.py", params: [["门槛", "recall_threshold"], ["最多", "inject_top_k"]] },
            { name: "翻深一点", desc: "问旧事时多翻几条，没找到就让她照实说想不起来。", src: "persona.py · recall_asking" }] },
    { id: "decay", name: "代谢·淡忘", color: "#8c90ff", c: [330, 320, 120], r: [72, 42, 55], fill: 30,
      desc: "艾宾浩斯遗忘：太久没提的慢慢淡掉，被想起一次就牢一点；本身重要的不会淡。删掉的先进回收站，每天整库备份。",
      fns: [{ name: "遗忘曲线", desc: "越新掉得越快，重要的、带情绪的、被想起过的掉得慢。", src: "textutil.py · decay_rate" },
            { name: "回收站", desc: "删掉的不是真删，/记忆 回收站 能找回。", src: "store.py · delete" },
            { name: "备份", desc: "每天一份整库快照。", src: "store_extra.py · backup_db", params: [["保留", "backup_keep"]] }] },
    { id: "limbic", name: "情绪", color: "#d77bff", c: [255, 95, 150], r: [78, 55, 60], fill: 36,
      desc: "他说的每句话都会触动她：情绪几十分钟就淡，心境持续几个小时，亲近和安全感按天变。规则读不懂的话交给模型读心。",
      fns: [{ name: "规则评估", desc: "被夸会害羞，他累了会心疼，被凶会委屈。", src: "heart.py · appraise" },
            { name: "读心", desc: "反话、含蓄的话交给后台模型，下一轮带着。", src: "heart.py · parse_appraisal" },
            { name: "三层", desc: "情绪（快）→ 心境（慢）→ 关系（更慢）。", src: "heart.py · Heart" }] },
    { id: "life", name: "她的一天", color: "#8be36f", c: [390, 195, -110], r: [72, 62, 60], fill: 34,
      desc: "她自己的生活：每天一份作息、精力跟着走；隔一阵会顺带想起一件很久没提的旧事；约好的事快到了会先开口。",
      fns: [{ name: "作息", desc: "同一天怎么问都对得上，被问在干嘛时一定放进去。", src: "life.py" },
            { name: "顺带想起", desc: "挑一条很久没想起、但重要的旧事。", src: "store_extra.py · dormant_pick", params: [["每几轮", "muse_every"]] },
            { name: "主动找人", desc: "约定快到、他好久没来时先开口，不连发。", src: "speak.py" }] },
    { id: "output", name: "表达", color: "#ffa65c", c: [400, -70, 40], r: [72, 70, 60], fill: 34,
      desc: "她说出口的话，以及这一轮交给模型的东西：人设留在系统提示，心里那块放进这一轮。",
      fns: [{ name: "注入", desc: "人设稳定不变（缓存命中），每轮变的放进本轮临时消息。", src: "main.py · inject_self_block" },
            { name: "分段回复", desc: "一大段拆成几条，停顿跟着心情走。", src: "speak.py" }] },
    { id: "introspect", name: "内省·反思", color: "#ff4f6d", c: [270, -228, -120], r: [66, 45, 55], fill: 30,
      desc: "每天睡前回想一次：把零散的事归纳成「我对他的认识」，反复发生的归纳成习惯；被拦下的话攒成差评素材。",
      fns: [{ name: "每日反思", desc: "每条认识至少引用两条记忆当依据。", src: "brain.py · daily" },
            { name: "归纳习惯", desc: "几条快淡掉的同类经历归纳成一条习惯，原文留着。", src: "store_extra.py · consolidate" },
            { name: "差评", desc: "/差评 归纳 成说话规则。", src: "persona.py · rules" }] },
  ];
  const REG = Object.fromEntries(REGIONS.map((r) => [r.id, r]));
  // 长期记忆库按种类分扇区
  const KINDS = {
    episodic: { name: "经历", color: "#ff9a3c" }, semantic: { name: "事实", color: "#ffe066" }, preference: { name: "偏好", color: "#ff8fb1" },
    taboo: { name: "忌讳", color: "#ff5f7e" }, address: { name: "称呼", color: "#c49bff" }, habit: { name: "习惯", color: "#5cc8ff" },
    core: { name: "底线", color: "#f4f0c0" }, catchphrase: { name: "口头禅", color: "#b8f59a" }, promise: { name: "约定", color: "#63e6a0" },
  };
  const KIND_ORDER = ["episodic", "semantic", "preference", "taboo", "address", "habit", "core", "catchphrase", "promise"];
  // 脑区之间的通路（只画线；亮起来的光都是真事件）
  const FLOWS = [["input", "working"], ["input", "limbic"], ["input", "hippo"], ["working", "core"], ["core", "ltm"], ["core", "graph"],
    ["hippo", "ltm"], ["hippo", "graph"], ["working", "output"], ["limbic", "output"], ["self", "working"], ["guard", "output"],
    ["life", "working"], ["life", "ltm"], ["decay", "ltm"], ["introspect", "working"], ["introspect", "ltm"], ["graph", "life"]];
  // 后台记的「她用到了哪块」→ 脑区
  const TRACE = { "听": "input", "说": "output", "心": "limbic", "想起": "core", "记下": "hippo", "知道的": "working", "关于他": "working",
    "约定": "working", "体会": "introspect", "自我": "self", "一天": "life", "关系": "graph", "把关": "guard" };
  const GRAY = "#5a6494";

  // ── 小工具
  function prng(seed) { let a = seed >>> 0; return () => { a = (a + 0x6D2B79F5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; }
  function hash(s) { let h = 2166136261; s = String(s); for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); } return h >>> 0; }
  const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
  const rgbC = {};
  function rgb(hex) { if (rgbC[hex]) return rgbC[hex]; const h = String(hex).replace("#", ""); const v = [parseInt(h.slice(0, 2), 16) || 0, parseInt(h.slice(2, 4), 16) || 0, parseInt(h.slice(4, 6), 16) || 0]; rgbC[hex] = v; return v; }
  const rgba = (hex, a) => { const [r, g, b] = rgb(hex); return `rgba(${r},${g},${b},${a})`; };
  // 球面上均匀撒点（斐波那契）
  function sph(n, i) { const y = 1 - 2 * (i + 0.5) / n, r = Math.sqrt(Math.max(0, 1 - y * y)), th = i * 2.399963229728653; return [Math.cos(th) * r, y, Math.sin(th) * r]; }

  function create(canvas, opts) {
    opts = opts || {};
    const reduce = !!opts.reduceMotion;
    const raf = opts.raf || (root.requestAnimationFrame ? root.requestAnimationFrame.bind(root) : (f) => setTimeout(() => f(Date.now()), 33));
    const clock = opts.clock || (() => (root.performance && root.performance.now ? root.performance.now() : Date.now()));
    const font = opts.font || "system-ui, sans-serif";
    const doc = root.document;
    // 光晕贴图（每种颜色画一次）
    const sprites = {};
    function sprite(hex) {
      if (sprites[hex]) return sprites[hex];
      const c = opts.makeCanvas ? opts.makeCanvas(64, 64) : doc.createElement("canvas");
      c.width = c.height = 64;
      const g = c.getContext("2d"), gr = g.createRadialGradient(32, 32, 0, 32, 32, 32);
      gr.addColorStop(0, rgba(hex, 1)); gr.addColorStop(0.12, rgba(hex, 0.95)); gr.addColorStop(0.32, rgba(hex, 0.32));
      gr.addColorStop(0.62, rgba(hex, 0.06)); gr.addColorStop(1, rgba(hex, 0));
      g.fillStyle = gr; g.fillRect(0, 0, 64, 64);
      sprites[hex] = c; return c;
    }

    const S = {
      nodes: [], edges: [], byKey: new Map(), adj: [], N: 0, X: [], Y: [], Z: [], K: [],
      yaw: -0.35, pitch: 0.12, zoom: 1, panX: 0, panY: 0, spin: !reduce, w: 1, h: 1, dpr: 1, base: 1, cx: 0, cy: 0,
      sel: null, focus: null, hover: -1, mouse: null, drag: null, dragged: false,
      sparks: [], floats: [], timers: [], queue: [], starts: [], running: false, dead: false, t: 0, last: 0,
      inset: opts.inset || { left: 0, right: 0, top: 0, bottom: 0 }, me: opts.me || "她",
    };
    REGIONS.forEach((r) => { r.nodes = []; r.hub = null; r.count = 0; r.lastAt = -1e12; });

    // ── 场景
    function addNode(o) {
      o.i = S.nodes.length; o.cx = o.x; o.cy = o.y; o.cz = o.z; o.tx = o.x; o.ty = o.y; o.tz = o.z;
      o.alpha = o.alpha === undefined ? 1 : o.alpha; o.ta = o.ta === undefined ? o.alpha : o.ta;
      o.hl = 0; o.hc = "#fff3b0"; o.hlEnd = 0; o.ph = (hash(o.key || o.i) % 1000) / 1000 * TAU; o.grow = o.grow === undefined ? 1 : o.grow;
      S.nodes.push(o); S.adj.push([]); S.N = S.nodes.length;
      REG[o.region].nodes.push(o);
      if (o.key) S.byKey.set(o.key, o);
      return o;
    }
    const ekeys = new Set();
    function link(a, b, kind, color, extra) {
      if (!a || !b || a === b) return;
      const k = Math.min(a.i, b.i) + "-" + Math.max(a.i, b.i);
      if (ekeys.has(k)) return;
      ekeys.add(k);
      S.edges.push(Object.assign({ a: a.i, b: b.i, kind, color: color || a.color }, extra || {}));
      S.adj[a.i].push(b.i); S.adj[b.i].push(a.i);
    }
    function nearest(list, k, kind, color) {
      if (list.length > 420) return;
      list.forEach((a) => {
        const ds = list.filter((b) => b !== a).map((b) => [(a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2, b]).sort((p, q) => p[0] - q[0]);
        ds.slice(0, k).forEach(([, b]) => link(a, b, kind, color));
      });
    }
    function regionOfPoint(p) {
      const k = p.k[0];
      if (k === "e") return "graph";
      if (k === "s") return "self";
      if (k === "m" && p.kind === "reflection") return "introspect";
      return "ltm";
    }
    function colorOfPoint(p) {
      const reg = regionOfPoint(p);
      if (reg === "ltm") return (KINDS[p.kind] || KINDS.semantic).color;
      if (reg === "graph") return "#9ff4ff";
      if (reg === "self") return "#f0c8ff";
      return "#ffc2cc";
    }
    function styleOf(n) {
      const p = n.rec; if (!p) return;
      const s = clamp(+p.s || 0.5, 0, 1), w = clamp(+p.w || 0.5, 0, 1);
      if (n.region === "ltm") { n.size = 1.7 + 2.6 * w; n.ta = 0.32 + 0.68 * s; }
      else if (n.region === "graph") n.size = 1.8 + 3.4 * w;
      else n.size = 2.6 + 1.2 * w;
      n.alpha = n.grow < 1 ? n.alpha : n.ta;
    }
    function build(snap) {
      const rnd = prng(20261127);
      const jit = () => (rnd() - 0.5) * 0.28;
      S.nodes = []; S.edges = []; S.adj = []; S.byKey = new Map(); S.N = 0; ekeys.clear();
      REGIONS.forEach((r) => { r.nodes = []; r.hub = null; });
      const pts = (snap && snap.points) || [];
      const by = {};
      pts.forEach((p) => { if (p && typeof p.k === "string") (by[regionOfPoint(p)] = by[regionOfPoint(p)] || []).push(p); });
      REGIONS.forEach((r) => {
        if (r.id === "ltm" || r.id === "graph") return;
        const [cx, cy, cz] = r.c, [rx, ry, rz] = r.r;
        r.hub = addNode({ type: "hub", region: r.id, name: r.name, color: r.color, x: cx, y: cy - ry * 0.12, z: cz + rz * 0.2, size: 6.4 });
        r.fns.forEach((f, i) => { const q = sph(r.fns.length, i); link(r.hub, addNode({ type: "fn", region: r.id, name: f.name, fn: f, color: r.color, x: cx + q[0] * rx * 0.55, y: cy + q[1] * ry * 0.55, z: cz + q[2] * rz * 0.55, size: 4 }), "intra"); });
        for (let i = 0; i < r.fill; i++) {
          const q = sph(r.fill, i), k = 0.5 + 0.5 * Math.cbrt(rnd());
          addNode({ type: "neuron", region: r.id, color: r.color, x: cx + (q[0] + jit()) * rx * k, y: cy + (q[1] + jit()) * ry * k, z: cz + (q[2] + jit()) * rz * k, size: 1 + rnd() * 1.1 });
        }
        nearest(r.nodes.filter((n) => n.type !== "hub"), 2, "intra");
        const data = (by[r.id] || []).slice().sort((a, b) => (b.at || 0) - (a.at || 0));
        data.forEach((p, i) => {
          const q = sph(Math.max(1, data.length), i), k = 0.82 + 0.12 * ((hash(p.k) % 100) / 100);
          const n = addNode({ type: "mem", region: r.id, key: p.k, rec: p, name: p.t || p.k, color: colorOfPoint(p), x: cx + q[0] * rx * k, y: cy + q[1] * ry * k, z: cz + q[2] * rz * k, size: 2.6 });
          styleOf(n); link(r.hub, n, "intra", n.color);
        });
      });
      // 情绪中心：她的心
      { const r = REG.limbic; addNode({ type: "mem", region: "limbic", key: "heart", rec: { k: "heart", t: S.me + "的心" }, name: S.me + "的心", color: "#f0c8ff", x: r.c[0], y: r.c[1] + 8, z: r.c[2] - 10, size: 5.2 }); link(r.hub, S.byKey.get("heart"), "intra", "#f0c8ff"); }
      // 神经图谱：人和物排成一颗球
      {
        const r = REG.graph, [cx, cy, cz] = r.c, [rx, ry, rz] = r.r;
        r.hub = addNode({ type: "hub", region: "graph", name: r.name, color: r.color, x: cx, y: cy - ry * 0.15, z: cz + rz * 0.3, size: 6.4 });
        r.fns.forEach((f, i) => { const a = i / r.fns.length * TAU; link(r.hub, addNode({ type: "fn", region: "graph", name: f.name, fn: f, color: r.color, x: cx + Math.cos(a) * rx * 0.3, y: cy + ry * 0.05, z: cz + Math.sin(a) * rz * 0.3, size: 4 }), "intra"); });
        const list = (by.graph || []).slice().sort((a, b) => (b.w || 0) - (a.w || 0));
        const ents = list.map((p, i) => { const q = sph(list.length, i), k = 0.78 + 0.22 * rnd(); const n = addNode({ type: "mem", region: "graph", key: p.k, rec: p, name: p.t || p.k, color: colorOfPoint(p), x: cx + q[0] * rx * k, y: cy + q[1] * ry * k, z: cz + q[2] * rz * k, size: 2 }); styleOf(n); return n; });
        if (!(snap && snap.links && snap.links.some((l) => l.kind === "rel"))) nearest(ents, 2, "intra", r.color);
      }
      // 长期记忆库：规整的格点，按种类分扇区，越新越靠里
      {
        const r = REG.ltm, [cx, cy, cz] = r.c, [rx, ry, rz] = r.r;
        const data = by.ltm || [], M = data.length;
        r.hub = addNode({ type: "hub", region: "ltm", name: r.name, color: r.color, x: cx, y: cy - ry * 0.55, z: cz + rz * 0.15, size: 6.4 });
        if (M) {
          let sp = Math.cbrt(4 / 3 * Math.PI * rx * ry * rz / (M * 1.1)), cells = [];
          for (let tries = 0; tries < 40; tries++) {
            cells = [];
            const nx = Math.ceil(rx / sp), ny = Math.ceil(ry / sp), nz = Math.ceil(rz / sp);
            for (let i = -nx; i <= nx; i++) for (let j = -ny; j <= ny; j++) for (let k = -nz; k <= nz; k++) {
              const x = i * sp, y = j * sp, z = k * sp, q = (x / rx) ** 2 + (y / ry) ** 2 + (z / rz) ** 2;
              if (q <= 1) cells.push({ i, j, k, x, y, z, q });
            }
            if (cells.length >= M) break;
            sp *= 0.94;
          }
          cells.sort((a, b) => a.q - b.q); cells = cells.slice(0, M);
          cells.forEach((c) => { c.ang = Math.atan2(c.z, c.x); }); cells.sort((a, b) => a.ang - b.ang);
          const grid = new Map(); let off = 0;
          KIND_ORDER.concat(["other"]).forEach((kind) => {
            const ms = data.filter((p) => (KINDS[p.kind] ? p.kind : "other") === kind).sort((a, b) => (b.at || 0) - (a.at || 0));
            if (!ms.length) return;
            const sector = cells.slice(off, off + ms.length).sort((a, b) => a.q - b.q); off += ms.length;
            let mx = 0, mz = 0;
            ms.forEach((p, idx) => {
              const c = sector[idx]; if (!c) return;
              const n = addNode({ type: "mem", region: "ltm", key: p.k, rec: p, name: p.t || p.k, color: colorOfPoint(p), x: cx + c.x, y: cy + c.y, z: cz + c.z, size: 3 });
              styleOf(n); n.gi = [c.i, c.j, c.k]; grid.set(c.i + "," + c.j + "," + c.k, n); mx += c.x; mz += c.z;
            });
            const L = ms.length, d = Math.hypot(mx / L, mz / L) || 1, K = KINDS[kind] || { name: "其他", color: "#d0d4f0" };
            link(r.hub, addNode({ type: "kind", region: "ltm", name: K.name + " " + L, kind, color: K.color, x: cx + mx / L + (mx / L) / d * rx * 0.35, y: cy - ry * 0.95, z: cz + mz / L + (mz / L) / d * rz * 0.35, size: 3.4 }), "intra", K.color);
          });
          r.nodes.forEach((n) => { if (!n.gi) return; const [i, j, k] = n.gi; [(i + 1) + "," + j + "," + k, i + "," + (j + 1) + "," + k, i + "," + j + "," + (k + 1)].forEach((key) => { const o = grid.get(key); if (o) link(n, o, "lattice", n.color); }); });
        }
      }
      // 快照里的线：关系、记忆挂着的人和物
      ((snap && snap.links) || []).forEach((l) => {
        const a = S.byKey.get(l.a), b = S.byKey.get(l.b);
        if (a && b) link(a, b, l.kind === "rel" ? (l.past ? "relpast" : "rel") : "ment", l.kind === "rel" ? "#8ff7ff" : "#8fa2ff", l.rel ? { rel: l.rel } : null);
      });
      FLOWS.forEach(([a, b]) => link(REG[a].hub, REG[b].hub, "flow", REG[a].color));
      if (S.sel) S.sel = S.sel.key ? S.byKey.get(S.sel.key) || null : (S.sel.type === "hub" ? REG[S.sel.region].hub : null);
      S.hover = -1; S.sparks = []; S.floats = [];
      wake();
    }

    // ── 相机：三维 → 屏幕
    const F = 1100, OX = -20, OY = 30, SHELL = { rx: 560, ry: 410, rz: 390, cy: 30 };
    function resize() {
      const rc = canvas.getBoundingClientRect();
      S.w = Math.max(1, rc.width); S.h = Math.max(1, rc.height); S.dpr = Math.min(2, root.devicePixelRatio || 1);
      const W = Math.round(S.w * S.dpr), H = Math.round(S.h * S.dpr);
      if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }
      const ins = typeof S.inset === "function" ? S.inset() : S.inset;
      const x0 = ins.left || 0, x1 = S.w - (ins.right || 0), y0 = ins.top || 0, y1 = S.h - (ins.bottom || 0);
      S.cx = (x0 + x1) / 2; S.cy = (y0 + y1) / 2;
      S.base = Math.min(Math.max(80, x1 - x0) / 1120, Math.max(80, y1 - y0) / 760);
    }
    function proj(x, y, z, out) {
      const cy = Math.cos(S.yaw), sy = Math.sin(S.yaw), cp = Math.cos(S.pitch), sp = Math.sin(S.pitch);
      x -= OX; y -= OY;
      const x1 = x * cy - z * sy, z1 = x * sy + z * cy, y1 = y * cp - z1 * sp, z2 = y * sp + z1 * cp;
      const s = F / (F + z2) * S.base * S.zoom;
      out[0] = S.cx + S.panX + x1 * s; out[1] = S.cy + S.panY + y1 * s; out[2] = z2; out[3] = s;
      return out;
    }
    const tmp = [0, 0, 0, 0];
    function projectAll() {
      for (let i = 0; i < S.N; i++) { const n = S.nodes[i]; proj(n.cx, n.cy, n.cz, tmp); S.X[i] = tmp[0]; S.Y[i] = tmp[1]; S.Z[i] = tmp[2]; S.K[i] = tmp[3]; }
    }
    const depth = (z) => 1 - clamp((z + 460) / 920, 0, 1) * 0.58;
    const lit = (r) => r.count > 0 || S.t - r.lastAt < 120000;

    // ── 动画：光沿着线跑、点亮、飘字
    function spark(a, b, color, delay, dur, size) {
      if (!a || !b || reduce || S.sparks.length > 420) return;
      S.sparks.push({ a, b, color, start: S.t + (delay || 0) * 1000, dur: (dur || 0.8) * 1000, size: size || 2.4 });
    }
    function flash(n, color, ms, k) {
      if (!n) return;
      n.hc = color || "#fff3b0"; n.thl = k === undefined ? 1 : k; n.hlEnd = S.t + (ms || 2400);
      const r = REG[n.region]; if (r) r.lastAt = S.t;
    }
    function pulse(id, color, ms) { const r = REG[id]; if (r && r.hub) { flash(r.hub, color || r.color, ms || 1800, 1); r.lastAt = S.t; } }
    function floatText(n, text, color, delay) { if (n && S.floats.length < 60) S.floats.push({ n, text: String(text).slice(0, 12), color: color || "#ffffff", start: S.t + (delay || 0) * 1000, dur: 2200 }); }
    function later(ms, fn) { S.timers.push({ at: S.t + ms, fn }); }
    const H = (id) => REG[id] && REG[id].hub;
    function nodeOf(key, mk, ev) {
      const n = S.byKey.get(key); if (n && !n.gone) return n;
      if (!mk) return null;
      // 刚记下、开场时还没有的：插一颗新光点
      const it = ev && (ev.items || []).find((x) => x.k === key);
      const p = { k: key, kind: "semantic", w: 0.5, s: 0.9, t: it && it.t ? it.t : "" };
      const reg = regionOfPoint(p), R = REG[reg]; if (!R || !R.hub) return null;
      const u = Math.random() * 2 - 1, th = Math.random() * TAU, rr = Math.sqrt(1 - u * u), k = reg === "ltm" ? 0.97 : 0.8;
      const n2 = addNode({ type: "mem", region: reg, key, rec: p, name: p.t || key, color: colorOfPoint(p), x: R.c[0] + Math.cos(th) * rr * R.r[0] * k, y: R.c[1] + u * R.r[1] * k, z: R.c[2] + Math.sin(th) * rr * R.r[2] * k, size: 2.6, alpha: 0, grow: 0 });
      styleOf(n2); link(R.hub, n2, "intra", n2.color);
      return n2;
    }
    function tempMsg(region, color) {
      const R = REG[region]; if (!R || !R.hub) return null;
      const u = Math.random() * 2 - 1, th = Math.random() * TAU, rr = Math.sqrt(1 - u * u);
      const x = R.c[0] + Math.cos(th) * rr * R.r[0] * 0.8, y = R.c[1] + u * R.r[1] * 0.8, z = R.c[2] + Math.sin(th) * rr * R.r[2] * 0.8;
      // v5.17.2.4 用过、已经暗掉的临时光点拿来再用（以前每条「听」「说」都新建一个、从不删，开一整天越来越卡）
      const old = R.nodes.find((m) => m.temp && m.gone);
      if (old) {
        old.x = old.cx = old.tx = x; old.y = old.cy = old.ty = y; old.z = old.cz = old.tz = z;
        old.color = color; old.alpha = 0; old.ta = 1; old.hl = 0; old.thl = 0; old.hlEnd = 0; old.gone = false;
        old.expire = S.t + 4200;
        return old;
      }
      const n = addNode({ type: "mem", region, key: "", temp: true, rec: null, name: "", color, x, y, z, size: 2.8, alpha: 0, ta: 1 });
      n.expire = S.t + 4200;
      return n;
    }
    function animate(ev) {
      const reg = TRACE[ev.r] || (ev.r === "记下" ? "hippo" : "output");
      const tag = ev.tag || "", refs = Array.isArray(ev.refs) ? ev.refs : [];
      const R = REG[reg]; if (R) R.count++;
      if (ev.r === "记下" && tag === "淡忘") {
        pulse("decay"); REG.decay.count++;
        spark(H("decay"), H("ltm"), REG.decay.color, 0, 0.9, 2.6);
        const ns = REG.ltm.nodes.filter((n) => n.type === "mem");
        for (let i = 0; i < Math.min(8, ns.length); i++) { const n = ns[Math.floor(Math.random() * ns.length)]; later(700 + i * 90, () => flash(n, GRAY, 1800, 0.7)); }
        floatText(H("decay"), (ev.n || "") + " 件淡了", "#c4c8ff", 0.4);
        return;
      }
      pulse(reg);
      switch (ev.r) {
        case "听": { const n = tempMsg("input", "#d8d0ff"); if (n) { flash(n, "#d8d0ff", 3600, 1); spark(n, H("working"), REG.input.color, 0.15, 0.9, 2.4); } spark(H("input"), H("limbic"), REG.input.color, 0.3, 0.8, 2); break; }
        case "说": { spark(H("working"), H("output"), REG.working.color, 0, 0.7, 2.2); const n = tempMsg("output", "#ffd0a6"); if (n) { later(500, () => flash(n, "#ffd0a6", 3600, 1)); spark(H("output"), n, REG.output.color, 0.5, 0.6, 2.2); } break; }
        case "心": { spark(H("input"), H("limbic"), REG.limbic.color, 0, 0.8, 2.6); const c = S.byKey.get("heart"); if (c) later(700, () => { flash(c, "#f0c8ff", 2600, 1); if (tag) floatText(c, tag.replace(/^读心·/, "读心 "), "#f0c8ff"); }); spark(H("limbic"), H("output"), REG.limbic.color, 1, 0.8, 2); break; }
        case "想起": {
          const core = H("core");
          spark(H("working"), core, REG.working.color, 0, 0.6, 2.6);
          refs.slice(0, 12).forEach((k, i) => {
            const n = nodeOf(k, false); if (!n) return;
            spark(core, n, REG.core.color, 0.5 + i * 0.07, 0.75, 2.1);
            later(1300 + i * 280, () => { flash(n, "#fff3b0", 3400, 1); floatText(n, "#" + (i + 1), "#fff3b0"); });
            if (n.region === "ltm" && S.adj[n.i].some((j) => S.nodes[j].region === "graph")) spark(core, H("graph"), REG.graph.color, 0.6, 0.7, 2.2);
          });
          later(1500 + refs.length * 280, () => spark(core, H("working"), REG.core.color, 0, 0.8, 2.4));
          if (tag) floatText(core, tag, "#ffe57a", 0.3);
          break;
        }
        case "关于他": case "知道的": case "约定": case "体会": case "自我": {
          const w = H("working");
          if (ev.r === "自我") spark(H("self"), w, REG.self.color, 0, 0.8, 2.6);
          if (ev.r === "体会") spark(H("introspect"), w, REG.introspect.color, 0, 0.8, 2.6);
          refs.slice(0, 12).forEach((k, i) => { const n = nodeOf(k, false); if (!n) return; later(i * 70, () => flash(n, "#ffd9a8", 2800, 0.9)); spark(n, w, (REG[n.region] || REG.ltm).color, 0.1 + i * 0.06, 0.9, 2); });
          if (tag) floatText(w, tag, "#ffd0e8", 0.2);
          later(1100, () => spark(w, H("output"), REG.working.color, 0, 0.8, 2.2));
          break;
        }
        case "一天": spark(H("life"), H("working"), REG.life.color, 0.1, 0.9, 3); if (tag) floatText(H("life"), tag, "#d6ffc4", 0.3); break;
        case "把关": spark(H("guard"), H("output"), REG.guard.color, 0, 0.8, 2.6); floatText(H("guard"), "改了几句", "#ffc0dc", 0.3); break;
        case "关系": {
          spark(H("hippo"), H("graph"), REG.hippo.color, 0, 0.9, 2.8);
          refs.slice(0, 10).forEach((k, i) => { const n = nodeOf(k, false); if (n) later(600 + i * 120, () => flash(n, "#bff9ff", 2600, 0.9)); });
          floatText(H("graph"), "+" + (ev.n || 0) + " 关系", "#bff9ff", 0.6);
          break;
        }
        case "记下": {
          const hp = H("hippo");
          spark(H("input"), hp, REG.input.color, 0, 0.7, 2.2);
          refs.slice(0, 6).forEach((k, i) => {
            const n = nodeOf(k, true, ev); if (!n) return;
            if (n.grow >= 1 && n.rec) { n.grow = 0; n.alpha = 0; }
            spark(hp, n, REG.hippo.color, 0.4 + i * 0.1, 0.9, 2.8);
            later(1200 + i * 120, () => { flash(n, n.region === "introspect" ? "#ffd0dc" : "#b6ffe6", 3200, 1); floatText(n, ev.tag || "记下", "#b6ffe6"); });
          });
          break;
        }
        default: refs.forEach((k) => { const n = nodeOf(k, false); if (n) flash(n, "#fff3b0", 2000, 0.8); });
      }
    }
    // 限速：一秒最多开始 8 个动画，排队超过 40 个丢最早的（列表里照样有）
    function push(events) { (events || []).forEach((ev) => { S.queue.push(ev); while (S.queue.length > 40) S.queue.shift(); }); wake(); }
    function pump() {
      while (S.starts.length && S.t - S.starts[0] > 1000) S.starts.shift();
      while (S.queue.length && S.starts.length < 8) { const ev = S.queue.shift(); S.starts.push(S.t); try { animate(ev); } catch (e) { /* 一条出错不影响别的 */ } }
    }
    // 开场：最近半小时用到过的脑区算「亮着」，用到的光点留一点余光
    function warm(events, nowS) {
      (events || []).forEach((ev) => {
        const reg = TRACE[ev.r]; if (!reg) return;
        const age = Math.max(0, (nowS || Date.now() / 1000) - ev.ts);
        REG[reg].count++;
        if (ev.r === "记下" && ev.tag === "淡忘") REG.decay.count++;
        (ev.refs || []).forEach((k) => { const n = S.byKey.get(k); if (n && age < 600) { n.hc = "#fff3b0"; n.hl = n.thl = 0.35 * (1 - age / 600); n.hlEnd = S.t + 4000; } });
      });
      wake();
    }
    // 检索演示：几路一起找，命中按名次一个个亮
    function demoRecall(hits) {
      const core = H("core"); pulse("core");
      spark(H("working"), core, REG.working.color, 0, 0.6, 2.6);
      (hits || []).slice(0, 12).forEach((h, i) => {
        const n = S.byKey.get(h.k); if (!n) return;
        spark(core, n, h.passed ? REG.core.color : "#9aa4d6", 0.5 + i * 0.08, 0.75, 2.1);
        later(1300 + i * 300, () => { flash(n, h.passed ? "#fff3b0" : "#9aa4d6", 3600, h.passed ? 1 : 0.55); floatText(n, h.passed ? "#" + (i + 1) : "差一点", h.passed ? "#fff3b0" : "#c4c8ff"); });
      });
      wake();
    }

    // ── 画
    function drawShell(ctx) {
      ctx.fillStyle = "#9fb0ff";
      const ring = (fn) => { for (let t = 0; t < 120; t++) { const p = fn(t / 120 * TAU); proj(p[0], p[1], p[2], tmp); ctx.globalAlpha = 0.05 + 0.15 * depth(tmp[2]); ctx.fillRect(tmp[0] - 0.8, tmp[1] - 0.8, 1.6, 1.6); } };
      [-0.55, 0, 0.55].forEach((v) => { const k = Math.sqrt(1 - v * v); ring((a) => [Math.cos(a) * SHELL.rx * k + OX, SHELL.cy + v * SHELL.ry, Math.sin(a) * SHELL.rz * k]); });
      [0, 1, 2, 3].forEach((m) => { const th = m / 4 * Math.PI; ring((a) => [Math.cos(a) * Math.cos(th) * SHELL.rx + OX, SHELL.cy + Math.sin(a) * SHELL.ry, Math.cos(a) * Math.sin(th) * SHELL.rz]); });
      ctx.globalAlpha = 1;
    }
    const EA = { intra: 0.13, lattice: 0.08, flow: 0.2, rel: 0.36, relpast: 0.12, ment: 0.06 };
    function focusSet() {
      if (S.focus && REG[S.focus]) return new Set(REG[S.focus].nodes.map((n) => n.i));
      if (S.sel) return new Set([S.sel.i].concat(S.adj[S.sel.i]));
      return null;
    }
    function drawEdges(ctx, fs) {
      ctx.globalCompositeOperation = "lighter";
      const groups = new Map();
      S.edges.forEach((e) => { const k = e.kind + "|" + e.color; if (!groups.has(k)) groups.set(k, { kind: e.kind, color: e.color, list: [] }); groups.get(k).list.push(e); });
      groups.forEach((g) => {
        ctx.strokeStyle = rgba(g.color, (EA[g.kind] || 0.1) * (fs ? 0.28 : 1));
        ctx.lineWidth = g.kind === "rel" || g.kind === "flow" ? 1.1 : 0.7;
        if (g.kind === "relpast" || g.kind === "flow") ctx.setLineDash(g.kind === "flow" ? [2, 5] : [4, 4]);
        ctx.beginPath();
        g.list.forEach((e) => { const A = S.nodes[e.a], B = S.nodes[e.b]; if (A.alpha < 0.25 || B.alpha < 0.25 || A.gone || B.gone) return; ctx.moveTo(S.X[e.a], S.Y[e.a]); ctx.lineTo(S.X[e.b], S.Y[e.b]); });
        ctx.stroke(); ctx.setLineDash([]);
      });
      if (fs) {
        ctx.lineWidth = 1;
        S.edges.forEach((e) => {
          const hit = S.focus ? (fs.has(e.a) || fs.has(e.b)) : (S.sel && (e.a === S.sel.i || e.b === S.sel.i));
          if (!hit) return;
          ctx.strokeStyle = rgba(e.color, Math.min(0.7, (EA[e.kind] || 0.1) * 4.5 + 0.08));
          ctx.beginPath(); ctx.moveTo(S.X[e.a], S.Y[e.a]); ctx.lineTo(S.X[e.b], S.Y[e.b]); ctx.stroke();
        });
      }
      ctx.globalCompositeOperation = "source-over";
    }
    function drawNodes(ctx, fs) {
      const order = []; for (let i = 0; i < S.N; i++) order.push(i);
      order.sort((a, b) => S.Z[b] - S.Z[a]);
      ctx.globalCompositeOperation = "lighter";
      order.forEach((i) => {
        const n = S.nodes[i]; if (n.alpha < 0.02 || n.gone) return;
        let a = n.alpha * depth(S.Z[i]);
        if (fs && !fs.has(i)) a *= 0.22;
        if (n.type !== "mem" && !lit(REG[n.region])) a *= 0.32;
        if (n.type === "neuron" && !reduce) a *= 0.62 + 0.38 * Math.sin(S.t * 0.0013 + n.ph);
        const r = Math.max(0.6, n.size * S.K[i] * 0.95 * (0.3 + 0.7 * n.grow)), x = S.X[i], y = S.Y[i];
        ctx.globalAlpha = a; ctx.drawImage(sprite(n.color), x - r * 2.7, y - r * 2.7, r * 5.4, r * 5.4);
        if (n.type === "fn" || n.type === "hub" || n.type === "kind") { ctx.strokeStyle = n.color; ctx.lineWidth = n.type === "hub" ? 1.6 : 1.1; ctx.globalAlpha = a * 0.9; ctx.beginPath(); ctx.arc(x, y, r * 1.55 + 1.5, 0, TAU); ctx.stroke(); }
        if (n.type === "hub" || n.type === "fn" || n.key === "heart" || (n.rec && n.rec.w >= 0.75)) { ctx.fillStyle = "#ffffff"; ctx.globalAlpha = a * 0.8; ctx.beginPath(); ctx.arc(x, y, Math.max(0.8, r * 0.35), 0, TAU); ctx.fill(); }
        if (n.hl > 0.02) {
          ctx.globalAlpha = Math.min(1, n.hl) * depth(S.Z[i]) * 0.95; const R = r * (5 + 7 * n.hl);
          ctx.drawImage(sprite(n.hc), x - R / 2, y - R / 2, R, R);
          if (n.hl > 0.6) { ctx.strokeStyle = n.hc; ctx.lineWidth = 1.3; ctx.beginPath(); ctx.arc(x, y, r * 2 + 3 + Math.sin(S.t * 0.006) * 1.5, 0, TAU); ctx.stroke(); }
        }
      });
      if (S.sel && !S.sel.gone) { const i = S.sel.i, r = Math.max(3, S.sel.size * S.K[i]); ctx.globalAlpha = 0.95; ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 1.4; ctx.beginPath(); ctx.arc(S.X[i], S.Y[i], r * 2.2 + 4 + (reduce ? 0 : Math.sin(S.t * 0.005) * 2), 0, TAU); ctx.stroke(); }
      // 光：沿弧线跑，拖一条尾巴
      for (let k = S.sparks.length - 1; k >= 0; k--) {
        const p = S.sparks[k], u = (S.t - p.start) / p.dur;
        if (u < 0) continue; if (u > 1) { S.sparks.splice(k, 1); continue; }
        for (let s = 0; s < 4; s++) {
          const v = u - s * 0.045; if (v < 0) break;
          const A = p.a, B = p.b, mx = (A.cx + B.cx) / 2, my = (A.cy + B.cy) / 2 - 70, mz = (A.cz + B.cz) / 2, w = 1 - v;
          proj(w * w * A.cx + 2 * w * v * mx + v * v * B.cx, w * w * A.cy + 2 * w * v * my + v * v * B.cy, w * w * A.cz + 2 * w * v * mz + v * v * B.cz, tmp);
          const R = p.size * tmp[3] * (1 - s * 0.2) * 3.2;
          ctx.globalAlpha = (1 - s * 0.24) * 0.95; ctx.drawImage(sprite(p.color), tmp[0] - R, tmp[1] - R, R * 2, R * 2);
        }
      }
      ctx.globalAlpha = 1; ctx.globalCompositeOperation = "source-over";
    }
    function text(ctx, s, x, y, f, color, glow) {
      ctx.font = f; ctx.textAlign = "center"; ctx.textBaseline = "alphabetic";
      if (glow) { ctx.shadowColor = glow; ctx.shadowBlur = 14; }
      ctx.fillStyle = color; ctx.fillText(s, x, y); ctx.shadowBlur = 0;
    }
    function drawLabels(ctx, fs) {
      REGIONS.forEach((r) => {
        const h = r.hub; if (!h) return;
        const on = lit(r), dim = fs && !fs.has(h.i);
        const a = (on ? 0.95 : 0.45) * (dim ? 0.35 : 1) * depth(S.Z[h.i]);
        ctx.globalAlpha = a;
        text(ctx, r.name, S.X[h.i], S.Y[h.i] - 14 - h.size * S.K[h.i], `600 ${Math.round(clamp(13 * S.base * S.zoom * 1.4, 11, 16))}px ${font}`, "#eef2ff", rgba(r.color, 0.9));
      });
      if (S.zoom * S.base > 0.55) REG.ltm.nodes.forEach((n) => {
        if (n.type !== "kind") return;
        ctx.globalAlpha = 0.85 * depth(S.Z[n.i]) * (fs && !fs.has(n.i) ? 0.35 : 1);
        text(ctx, n.name, S.X[n.i], S.Y[n.i] - 8, `500 11px ${font}`, n.color);
      });
      // 飘字
      for (let k = S.floats.length - 1; k >= 0; k--) {
        const f = S.floats[k], u = (S.t - f.start) / f.dur;
        if (u < 0) continue; if (u > 1) { S.floats.splice(k, 1); continue; }
        const i = f.n.i; ctx.globalAlpha = (u < 0.15 ? u / 0.15 : 1 - (u - 0.15) / 0.85);
        text(ctx, f.text, S.X[i], S.Y[i] - 12 - u * 26, `600 12px ${font}`, f.color, f.color);
      }
      ctx.globalAlpha = 1;
    }
    function step() {
      const t = clock(), dt = S.last ? Math.min(0.1, (t - S.last) / 1000) : 0; S.last = t; S.t = t;
      if (S.spin && !S.drag) S.yaw += dt * 0.06;
      for (let k = S.timers.length - 1; k >= 0; k--) if (S.timers[k].at <= t) { const f = S.timers[k].fn; S.timers.splice(k, 1); try { f(); } catch (e) { /* 不影响别的 */ } }
      pump();
      S.nodes.forEach((n) => {
        n.cx += (n.tx - n.cx) * 0.12; n.cy += (n.ty - n.cy) * 0.12; n.cz += (n.tz - n.cz) * 0.12;
        n.alpha += (n.ta - n.alpha) * 0.08; if (n.grow < 1) n.grow = Math.min(1, n.grow + dt * 1.2);
        if (n.hlEnd && t > n.hlEnd) n.thl = 0;
        n.hl += ((n.thl || 0) - n.hl) * (n.thl > n.hl ? 0.25 : 0.04);
        if (n.expire && t > n.expire) { n.ta = 0; if (n.alpha < 0.02) n.gone = true; }
      });
    }
    function draw() {
      resize(); projectAll();
      const ctx = canvas.getContext("2d");
      ctx.setTransform(S.dpr, 0, 0, S.dpr, 0, 0);
      ctx.clearRect(0, 0, S.w, S.h);
      const fs = focusSet();
      drawShell(ctx); drawEdges(ctx, fs); drawNodes(ctx, fs); drawLabels(ctx, fs);
    }
    function busy() { return S.spin || S.sparks.length || S.floats.length || S.timers.length || S.queue.length || S.drag || S.nodes.some((n) => n.hl > 0.02 || Math.abs(n.alpha - n.ta) > 0.01 || n.grow < 1); }
    function frame() {
      if (S.dead) { S.running = false; return; }
      step();
      if (!(doc && doc.hidden)) draw();
      if (busy() || !reduce) raf(frame); else S.running = false;
    }
    function wake() { if (S.running || S.dead) return; S.running = true; S.last = 0; raf(frame); }

    // ── 交互：拖动转、滚轮缩放、点选、悬停看是什么
    function hit(mx, my) {
      let best = -1, bd = 14;
      for (let i = 0; i < S.N; i++) {
        const n = S.nodes[i]; if (n.alpha < 0.1 || n.gone || n.type === "neuron" || n.temp) continue;
        const d = Math.hypot(S.X[i] - mx, S.Y[i] - my) - Math.max(2, n.size * S.K[i]) * 0.6;
        if (d < bd) { bd = d; best = i; }
      }
      return best;
    }
    function info(n) {
      if (!n) return null;
      const r = REG[n.region];
      return { key: n.key || "", type: n.type, region: n.region, regionName: r.name, color: n.color, name: n.name, fn: n.fn || null, kind: n.kind || (n.rec && n.rec.kind) || "", rec: n.rec || null,
               neighbors: S.adj[n.i].map((j) => S.nodes[j]).filter((m) => m.key && m.type === "mem").slice(0, 12).map((m) => ({ key: m.key, name: m.name, color: m.color, region: m.region })) };
    }
    const on = (el, ty, fn, o) => { if (el && el.addEventListener) el.addEventListener(ty, fn, o); };
    const loc = (ev) => { const rc = canvas.getBoundingClientRect(); return [ev.clientX - rc.left, ev.clientY - rc.top]; };
    on(canvas, "pointerdown", (ev) => { S.drag = { p: loc(ev), yaw: S.yaw, pitch: S.pitch, panX: S.panX, panY: S.panY, pan: ev.button === 2 || ev.shiftKey }; S.dragged = false; if (canvas.setPointerCapture) try { canvas.setPointerCapture(ev.pointerId); } catch (_) {} if (canvas.classList) canvas.classList.add("grabbing"); wake(); });
    on(canvas, "pointermove", (ev) => {
      const p = loc(ev); S.mouse = p;
      if (S.drag) {
        const dx = p[0] - S.drag.p[0], dy = p[1] - S.drag.p[1];
        if (Math.hypot(dx, dy) > 3) S.dragged = true;
        if (S.drag.pan) { S.panX = S.drag.panX + dx; S.panY = S.drag.panY + dy; }
        else { S.yaw = S.drag.yaw + dx * 0.006; S.pitch = clamp(S.drag.pitch + dy * 0.004, -1.1, 1.1); }
        wake(); return;
      }
      const i = hit(p[0], p[1]); S.hover = i;
      if (canvas.classList) canvas.classList.toggle("pointing", i >= 0);
      if (opts.onHover) opts.onHover(i >= 0 ? info(S.nodes[i]) : null, p);
      if (reduce) wake();
    });
    const up = (ev) => {
      if (!S.drag) return;
      const was = S.dragged; S.drag = null; if (canvas.classList) canvas.classList.remove("grabbing");
      if (!was) { const p = loc(ev), i = hit(p[0], p[1]); select(i >= 0 ? S.nodes[i] : null, true); }
      wake();
    };
    on(canvas, "pointerup", up); on(canvas, "pointercancel", () => { S.drag = null; });
    on(canvas, "pointerleave", () => { S.mouse = null; S.hover = -1; if (opts.onHover) opts.onHover(null); });
    on(canvas, "contextmenu", (ev) => ev.preventDefault());
    on(canvas, "wheel", (ev) => { ev.preventDefault(); S.zoom = clamp(S.zoom * Math.exp(-ev.deltaY * 0.0012), 0.45, 4); wake(); }, { passive: false });
    function select(n, user) {
      S.sel = n && n.type !== "neuron" ? n : null;
      if (S.sel && S.sel.type === "hub") { S.focus = S.sel.region; S.sel = null; } else if (S.sel) S.focus = null;
      if (user && opts.onSelect) opts.onSelect(n && n.type === "hub" ? { type: "region", region: n.region } : info(S.sel));
      wake();
    }
    let ro = null;
    if (root.ResizeObserver) { ro = new root.ResizeObserver(() => wake()); ro.observe(canvas); }

    return {
      regions: () => REGIONS.map((r) => ({ id: r.id, name: r.name, color: r.color, desc: r.desc, fns: r.fns, points: r.nodes.filter((n) => n.type === "mem" && !n.temp && !n.gone).length, lit: lit(r), count: r.count })),
      region: (id) => REG[id] || null, kinds: KINDS, trace: TRACE,
      setData: (snap) => { if (snap && snap.me) S.me = snap.me; build(snap); },
      push, warm, demoRecall, draw, step,
      focus: (id) => { S.focus = S.focus === id ? null : id; S.sel = null; wake(); return S.focus; },
      focused: () => S.focus,
      select: (key) => { const n = S.byKey.get(key); select(n || null, false); if (n) wake(); return n ? info(n) : null; },
      flashKey: (key) => { const n = S.byKey.get(key); if (n) { flash(n, "#fff3b0", 2600, 1); wake(); } },
      setSpin: (v) => { S.spin = !!v && !reduce; wake(); return S.spin; },
      reset: () => { S.yaw = -0.35; S.pitch = 0.12; S.zoom = 1; S.panX = 0; S.panY = 0; S.focus = null; S.sel = null; wake(); },
      setInset: (f) => { S.inset = f; wake(); },
      counts: () => ({ points: S.nodes.filter((n) => n.type === "mem" && !n.temp && !n.gone).length, lit: REGIONS.filter(lit).length }),
      state: S, destroy: () => { S.dead = true; if (ro) ro.disconnect(); },
    };
  }

  root.SBBrain = { create, version: "5.16" };
})(typeof window !== "undefined" ? window : globalThis);
