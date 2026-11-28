"""她的心 · AstrBot 后台面板的后端（插件可视化视图，AstrBot ≥ v4.24）。

页面在 views/panel/，由 AstrBot 后台用受限 iframe 加载，只有登录后台的管理员能打开。
这里注册几个只读接口给页面用：

  owners    有哪些人（下拉框）
  overview  她现在的心情、让她动心的事、两周心情、最近记下的、运行状态
  heart     只有心情（轮询用）
  graph     记忆图谱：人和物、它们之间的关系（含已经过去的）
  entity    点开一个人/物：跟它有关的记忆、关系、提起时的心情
  live      SSE：每 2 秒推一次心情和运行状态（页面里的心电线随之跳动）
  memories  v5.1 记忆库：翻页 / 搜，含隐藏的
  recall    v5.1 试一句话：她这一轮会想起哪几条、为什么；差一点没过门槛的也列出来
  memory_edit（POST）v5.1 改 / 删 / 隐藏 / 锁 / 置顶。走 cmd 车道，改动记进 revisions，删的进回收站
  extras    v5.9 她的设定和日子：关于他、她自己说过的、设定书、纪念日、约定（一次读齐）；v5.10 加她的一天
  extras_edit（POST）v5.9 在面板上改上面这些

看心情用的是心的副本，不会改动她真实的状态。只有 memory_edit / extras_edit 会写。
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List, Optional, Tuple

try:
    from .common import KIND_NAME, PLUGIN_NAME, VERSION, logger, JOURNAL
    from .store import phase_of, safe_text
    from . import heart as heartmod
    from . import days as daysmod
    from . import lore as loremod
    from . import life as lifemod
    from .textutil import parse_due, due_label, looks_like_instruction
except ImportError:  # pragma: no cover
    from common import KIND_NAME, PLUGIN_NAME, VERSION, logger, JOURNAL  # type: ignore
    from store import phase_of, safe_text  # type: ignore
    import heart as heartmod  # type: ignore
    import days as daysmod  # type: ignore
    import lore as loremod  # type: ignore
    import life as lifemod  # type: ignore
    from textutil import parse_due, due_label, looks_like_instruction  # type: ignore


def _ago(ts: float, now: Optional[float] = None) -> str:
    d = max(0.0, (now or time.time()) - float(ts or 0))
    if d < 3600:
        return f"{max(1, int(d // 60))} 分钟前"
    if d < 86400:
        return f"{int(d // 3600)} 小时前"
    if d < 86400 * 30:
        return f"{int(d // 86400)} 天前"
    return time.strftime("%m-%d", time.localtime(ts))


def _level(v: float) -> str:
    return "一点点" if v < 0.3 else "有点" if v < 0.55 else "很" if v < 0.8 else "特别"


# ─────────────────────────────── 人
def owners(p) -> Dict[str, Any]:
    """下拉框：库里出现过的人（记忆、心情、她的心），按最近活跃排。"""
    out: Dict[str, Dict[str, Any]] = {}
    o = str(p.config.get("owner_qq") or "").strip()
    if p.store:
        c = p.store._conn()
        try:
            for oid, n, last in c.execute(
                    "SELECT owner, COUNT(*), MAX(created_at) FROM memories WHERE status='active'"
                    " GROUP BY owner"):
                out.setdefault(oid, {"id": oid, "memories": 0, "last": 0})
                out[oid]["memories"] = int(n)
                out[oid]["last"] = max(out[oid]["last"], float(last or 0))
            for oid, last in c.execute("SELECT owner, MAX(ts) FROM emotions GROUP BY owner"):
                out.setdefault(oid, {"id": oid, "memories": 0, "last": 0})
                out[oid]["last"] = max(out[oid]["last"], float(last or 0))
            for (k,) in c.execute("SELECT key FROM state WHERE key LIKE 'heart:%'"):
                oid = k[len("heart:"):]
                out.setdefault(oid, {"id": oid, "memories": 0, "last": 0})
        finally:
            c.close()
    for oid in list(p._hearts):
        out.setdefault(oid, {"id": oid, "memories": 0, "last": 0})
        out[oid]["last"] = max(out[oid]["last"], float(p._active.get(oid, 0)))
    if o:
        out.setdefault(o, {"id": o, "memories": 0, "last": 0})
    rows = sorted(out.values(), key=lambda r: (r["id"] != o, -r["last"], -r["memories"]))
    for r in rows:
        r["label"] = _label(p, r["id"], o)
    return {"owners": rows[:200], "default": (o or (rows[0]["id"] if rows else ""))}


def _label(p, oid: str, owner_qq: str) -> str:
    if owner_qq and oid == owner_qq:
        return f"主人 {oid}"
    if oid.startswith("guest:"):
        return f"访客 {oid[6:]}"
    if oid.startswith("g") and ":" in oid:
        g, u = oid[1:].split(":", 1)
        return f"{u} · 在群 {g}"
    return oid or "（没有 ID）"


# ─────────────────────────────── 心
def heart(p, owner: str) -> Dict[str, Any]:
    """她对这个人现在的心情。用副本算时间流逝，不碰真实状态。"""
    me, you = p.me, p.you
    base = {"me": me, "you": you, "temperament": p.heart_temperament, "top": [], "valence": None,
            "arousal": 0.2, "headline": "很平静", "second": "", "cause": "", "causes": [],
            "empty": True, "enabled": bool(p.heart_enabled), "mood": "", "bond": None, "crisis": False}
    raw = ""
    with p._heart_lock:
        h = p._hearts.get(owner)
        if h is not None:
            raw = h.dump()
    if not raw and p.store:
        raw = p.store.state_get("heart:" + owner, "")
    if not raw:
        return base
    sh = heartmod.Heart.load(raw, p.heart_temperament, p.heart_sens, you, me)
    sh.settle()
    tops = sh.top(5, 0.03)
    base.update({
        "empty": False, "temperament": sh.temperament,
        "top": [{"e": sh.name(e), "v": round(v, 3)} for e, v in tops],
        "valence": None if sh.valence() is None else round(sh.valence(), 3),
        "arousal": round(sh.arousal(), 3),
        "causes": [{"t": time.strftime("%H:%M", time.localtime(ts)), "ago": _ago(ts), "e": sh.name(e),
                    "why": safe_text(why)} for ts, e, why in reversed(sh.causes[-8:])],
    })
    # v5.2：心境（慢）、关系（更慢）、危机
    base["mood"] = sh.mood_label() if hasattr(sh, "mood_label") else ""
    bd = getattr(sh, "bond", None)
    if bd:
        base["bond"] = {"close": round(bd.get("close", 0), 3), "secure": round(bd.get("secure", 0), 3)}
    base["crisis"] = bool(getattr(sh, "in_crisis", lambda *_: False)())
    strong = [(e, v) for e, v in tops if v >= 0.15]
    if strong:
        e1, v1 = strong[0]
        base["headline"] = _level(v1) + sh.name(e1)
        if len(strong) > 1:
            base["second"] = "又" + _level(strong[1][1]) + sh.name(strong[1][0])
        base["cause"] = safe_text(sh.cause_of(e1))
    return base


def _calendar(p, owner: str) -> List[Dict[str, Any]]:
    return [{"day": d, "v": None if v is None else round(v, 3), "e": e}
            for d, v, e in p.store.mood_calendar(owner, 14)]


def _day_curve(p, owner: str) -> List[Dict[str, Any]]:
    c = p.store._conn()
    try:
        rows = c.execute("SELECT ts, emotion, valence, intensity FROM emotions WHERE owner=? AND ts>=?"
                         " ORDER BY ts", (owner, time.time() - 86400)).fetchall()
    finally:
        c.close()
    return [{"ts": float(r[0]), "e": r[1], "v": round(float(r[2]), 3), "i": round(float(r[3] or .6), 3)}
            for r in rows[-120:]]


def runtime(p) -> Dict[str, Any]:
    perf = sorted(p._perf)
    with p._budget_lock:
        p._budget_roll()
        cu, eu = p._llm_used, p._emb_used
    return {
        "version": VERSION, "level": "基础" if p.basic else "完整",
        "via": p._inject_via or "", "inject_mode": p.inject_mode,
        "perf": {"n": len(perf), "mid": round(perf[len(perf) // 2], 1) if perf else None,
                 "p90": round(perf[min(len(perf) - 1, int(len(perf) * .9))], 1) if perf else None},
        "calls": {"chat": cu, "chat_cap": p.daily_llm_calls, "emb": eu, "emb_cap": p.daily_embed_calls},
        "queued": p.rt.bg.stats()["queued"],
        "proactive_on": bool(getattr(p, "_proactive_on", lambda: False)()),
        "proactive_today": sum(p._pro_reg.today(s, time.time()) for s in list(p._pro_reg.s))
        if getattr(p, "_pro_reg", None) else 0,
        # v5.5：今天模型花在哪、最近 3 天出过几种问题
        "by": dict(getattr(p, "_llm_by", {}) or {}),
        "problems": len(JOURNAL.recent(99, time.time() - 3 * 86400)),
    }


def overview(p, owner: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {"owner": owner, "heart": heart(p, owner), "runtime": runtime(p),
                           "calendar": [], "curve": [], "recent": [], "stats": {}, "promises": [],
                           "reflections": []}
    if not (p.memory_enabled and p.store):
        return out
    st = p.store
    out["calendar"] = _calendar(p, owner)
    out["curve"] = _day_curve(p, owner)
    c = st._conn()
    try:
        rows = c.execute("SELECT text, kind, importance, created_at FROM memories WHERE owner=?"
                         " AND status='active' AND invalid_at IS NULL AND hidden=0"
                         " AND kind<>'reflection' ORDER BY created_at DESC LIMIT 8", (owner,)).fetchall()
        kinds = c.execute("SELECT kind, COUNT(*) FROM memories WHERE owner=? AND status='active'"
                          " AND invalid_at IS NULL GROUP BY kind", (owner,)).fetchall()
        hidden = c.execute("SELECT COUNT(*) FROM memories WHERE owner=? AND status='active'"
                           " AND hidden=1", (owner,)).fetchone()[0]
        n_ent = c.execute("SELECT COUNT(*) FROM entities WHERE owner=?", (owner,)).fetchone()[0]
        n_rel = c.execute("SELECT COUNT(*) FROM relations WHERE owner=? AND invalid_at IS NULL",
                          (owner,)).fetchone()[0]
    finally:
        c.close()
    out["recent"] = [{"text": safe_text(r[0])[:80], "kind": KIND_NAME.get(r[1], r[1]),
                      "phase": phase_of(float(r[2] or .5)), "ago": _ago(r[3])} for r in rows]
    s = st.stats(owner)
    out["stats"] = {"total": s["total"], "by_phase": s["by_phase"], "hidden": int(hidden),
                    "kinds": {KIND_NAME.get(k, k): int(n) for k, n in kinds},
                    "entities": int(n_ent), "relations": int(n_rel)}
    out["promises"] = [{"text": safe_text(r["text"])[:40],
                        "due": time.strftime("%m-%d", time.localtime(r["due_at"])) if r["due_at"] else ""}
                       for r in st.promise_list(owner, "open", 5)]
    out["reflections"] = [safe_text(r["text"])[:60] for r in st.reflections(owner, 3)]
    return out


# ─────────────────────────────── 图谱
def _groups(names: List[str], edges: List[Tuple[str, str, float]], selfs: set) -> Dict[str, int]:
    """加权标签传播分圈子（确定性：按名字排序遍历，平票取编号小的）。「他 / 我」不参与，单独一组 0。"""
    adj: Dict[str, Dict[str, float]] = {n: {} for n in names}
    for a, b, w in edges:
        if a in selfs or b in selfs or a == b or a not in adj or b not in adj:
            continue
        adj[a][b] = adj[a].get(b, 0.0) + w
        adj[b][a] = adj[b].get(a, 0.0) + w
    order = sorted(n for n in names if n not in selfs)
    lab = {n: i for i, n in enumerate(order)}
    for _ in range(12):
        changed = False
        for n in order:
            if not adj[n]:
                continue
            score: Dict[int, float] = {}
            for m, w in adj[n].items():
                score[lab[m]] = score.get(lab[m], 0.0) + w
            best = max(score.items(), key=lambda kv: (kv[1], -kv[0]))[0]
            if best != lab[n] and score[best] > score.get(lab[n], 0.0):
                lab[n] = best
                changed = True
        if not changed:
            break
    # 重新编号：大圈子在前，从 1 开始；孤点归到 -1（没跟别人连着）
    sizes: Dict[int, int] = {}
    for n in order:
        sizes[lab[n]] = sizes.get(lab[n], 0) + 1
    rank = {g: i + 1 for i, (g, _) in enumerate(sorted(sizes.items(), key=lambda kv: (-kv[1], kv[0])))}
    out = {n: (rank[lab[n]] if adj[n] else -1) for n in order}
    for s in selfs:
        out[s] = 0
    return out


def graph(p, owner: str, limit: int = 80) -> Dict[str, Any]:
    """v5.3：动态图谱的数据。节点带圈子、提起时的心情、最早 / 最近一次提到、最近 7 天热度；
    边带生效 / 失效时间（时间回放用）。"""
    if not (p.memory_enabled and p.store):
        return {"nodes": [], "edges": [], "range": None}
    st = p.store
    now = time.time()
    c = st._conn()
    try:
        ents = c.execute(
            "SELECT e.id, e.name, e.etype, e.created_at, COUNT(m.id) n, MIN(m.created_at) first,"
            " MAX(m.created_at) last, SUM(m.created_at>=?) heat FROM entities e"
            " LEFT JOIN memory_entities me ON me.entity_id=e.id"
            " LEFT JOIN memories m ON m.id=me.memory_id AND m.status='active' AND m.invalid_at IS NULL AND m.hidden=0"
            " WHERE e.owner=? GROUP BY e.id ORDER BY n DESC LIMIT ?",
            (now - 7 * 86400, owner, limit)).fetchall()
        rels = c.execute("SELECT src, rel, dst, valid_at, invalid_at, memory_id FROM relations WHERE owner=?"
                         " ORDER BY invalid_at IS NOT NULL, valid_at DESC LIMIT 240", (owner,)).fetchall()
        # v5.15.1.4 她这半小时里想起过的记忆 → 挂着的人和物（图谱上会亮，参考 BigFatFish 的实时脑图）
        lit_m: Dict[int, float] = {}
        try:
            lit_m = p.recalled_since(owner, 1800.0) if hasattr(p, "recalled_since") else {}
        except Exception:
            lit_m = {}
        lit_e: Dict[str, float] = {}
        if lit_m:
            ids_ = list(lit_m)[:200]
            for mid, nm in c.execute("SELECT me.memory_id, e.name FROM memory_entities me JOIN entities e"
                                     " ON e.id=me.entity_id WHERE e.owner=? AND me.memory_id IN (%s)"
                                     % ",".join("?" * len(ids_)), [owner] + ids_).fetchall():
                lit_e[nm] = max(lit_e.get(nm, 0.0), lit_m.get(int(mid), 0.0))
        emos = c.execute("SELECT trigger, valence, ts FROM emotions WHERE owner=? AND trigger<>''"
                         " ORDER BY ts DESC LIMIT 800", (owner,)).fetchall()
    finally:
        c.close()
    try:
        from .store_extra import _ent_name
    except ImportError:  # pragma: no cover
        from store_extra import _ent_name  # type: ignore
    nodes: Dict[str, Dict[str, Any]] = {}
    for r in ents:
        first = r["first"] or r["created_at"]
        nm = _ent_name(r["name"])          # v5.9：老库里「《三体》」和「三体」是两个点，这里并成一个
        cur = nodes.get(nm)
        row = {"id": nm, "n": int(r["n"] or 0), "type": r["etype"] or "",
               "first": float(first or now), "last": float(r["last"] or first or now), "heat": int(r["heat"] or 0)}
        if cur:
            cur["n"] += row["n"]; cur["heat"] += row["heat"]
            cur["first"] = min(cur["first"], row["first"]); cur["last"] = max(cur["last"], row["last"])
            cur["type"] = cur["type"] or row["type"]
        else:
            nodes[nm] = row
    lit_n = {}
    for nm, ts in lit_e.items():
        nm = _ent_name(nm)
        lit_n[nm] = max(lit_n.get(nm, 0.0), ts)
    for nm, ts in lit_n.items():
        if nm in nodes:
            nodes[nm]["lit"] = round(ts, 1)
    edges = []
    for s, rel, dst, va, inv, mid in rels:
        s, dst = _ent_name(s), _ent_name(dst)
        for nm in (s, dst):
            if nm not in nodes:
                nodes[nm] = {"id": nm, "n": 0, "type": "", "first": float(va or now), "last": float(va or now),
                             "heat": 0}
            nodes[nm]["first"] = min(nodes[nm]["first"], float(va or now))
        ed = {"s": s, "t": dst, "rel": safe_text(rel), "past": inv is not None,
              "from": float(va or now), "to": float(inv) if inv is not None else None}
        if mid is not None and int(mid) in lit_m and inv is None:
            ed["lit"] = round(lit_m[int(mid)], 1)
            for nm in (s, dst):
                if nm in nodes and nodes[nm].get("lit", 0) < ed["lit"]:
                    nodes[nm]["lit"] = ed["lit"]
        edges.append(ed)
    selfs = {p.you, "我", p.me, "他", "她", "TA"}
    # 提起它时她的心情：情绪流水里原因提到这个名字的那些，取平均
    for nm, n in nodes.items():
        vs = [float(v) for trig, v, _ in emos if nm in (trig or "")] if len(nm) >= 2 and nm not in selfs else []
        n["mood"] = round(sum(vs) / len(vs), 3) if vs else None
        n["moods"] = len(vs)
        n["self"] = nm in selfs
    ns = sorted(nodes.values(), key=lambda n: (not n["self"], -n["n"], n["id"]))[:limit]
    keep = {n["id"] for n in ns}
    edges = [e for e in edges if e["s"] in keep and e["t"] in keep]
    grp = _groups(list(keep), [(e["s"], e["t"], 0.4 if e["past"] else 1.0) for e in edges],
                  {n["id"] for n in ns if n["self"]})
    for n in ns:
        n["group"] = grp.get(n["id"], -1)
    times = [n["first"] for n in ns if not n["self"]] + [e["from"] for e in edges]
    rng = {"min": min(times), "max": now} if times else None
    return {"nodes": ns, "edges": edges, "you": p.you, "range": rng, "now": now}


def entity(p, owner: str, name: str) -> Dict[str, Any]:
    name = (name or "").strip()[:40]
    if not (name and p.store):
        return {"name": name, "memories": [], "relations": [], "aliases": [], "moods": []}
    per = p.store.person(name, owner, 12)
    rels = p.store.relations_of(name, owner, True, 20)
    return {
        "name": per["name"], "aliases": per["aliases"][:6],
        "memories": [{"text": safe_text(m["text"])[:80], "ago": _ago(m["created_at"])} for m in per["memories"]],
        "moods": [[e, n] for e, n in per["moods"]],
        "relations": [{"s": r["src"], "rel": safe_text(r["rel"]), "t": r["dst"],
                       "past": r["invalid_at"] is not None} for r in rels],
    }


# ─────────────────────────────── v5.1 记忆库 / 试召回 / 编辑
def _mem_row(m: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
    return {"id": int(m["id"]), "text": safe_text(m.get("text") or "")[:200],
            "kind": KIND_NAME.get(m.get("kind"), m.get("kind") or ""),
            "phase": phase_of(float(m.get("importance") or .5)), "ago": _ago(m.get("created_at") or 0, now),
            "pinned": bool(m.get("pinned")), "locked": bool(m.get("locked")), "hidden": bool(m.get("hidden")),
            "conf": m.get("confidence") or "", "quote": safe_text(m.get("quote") or "")[:80],
            "source": m.get("source") or ""}


def memories(p, owner: str, q: str = "", page: int = 1, size: int = 20, trash: bool = False) -> Dict[str, Any]:
    if not (p.memory_enabled and p.store):
        return {"items": [], "total": 0, "page": 1, "pages": 1}
    st = p.store
    if trash:        # v5.3：回收站（删掉的，能恢复）
        rows = st.trash(owner, 50)
        items = []
        for r in rows:
            full = st.get(int(r["id"])) or dict(r)
            row = _mem_row(full)
            row["deleted"] = True
            items.append(row)
        return {"items": items, "total": len(items), "page": 1, "pages": 1, "trash": True}
    q = (q or "").strip()[:60]
    if q:
        hits = st.search(q, owner, 30, include_hidden=True)
        return {"items": [_mem_row(h) for h in hits], "total": len(hits), "page": 1, "pages": 1, "q": q}
    size = max(5, min(int(size or 20), 50))
    c = st._conn()
    try:
        total = c.execute("SELECT COUNT(*) FROM memories WHERE owner=? AND status='active' AND invalid_at IS NULL",
                          (owner,)).fetchone()[0]
        pages = max(1, (int(total) + size - 1) // size)
        page = max(1, min(int(page or 1), pages))
        rows = c.execute("SELECT * FROM memories WHERE owner=? AND status='active' AND invalid_at IS NULL"
                         " ORDER BY pinned DESC, created_at DESC LIMIT ? OFFSET ?",
                         (owner, size, (page - 1) * size)).fetchall()
    finally:
        c.close()
    return {"items": [_mem_row(dict(r)) for r in rows], "total": int(total), "page": page, "pages": pages}


_ROUTE_NAME = {"全文": "全文", "字面": "字面", "短词": "短词", "人和物": "同一个人/物", "上下文": "前几句提到的人/物",
               "上下文字面": "前几句的字面", "时间": "时间对得上", "向量": "意思相近", "模糊": "错别字兜底", "过滤": "标签/短语"}


def _why_text(w: Dict[str, Any]) -> List[str]:
    out = []
    rs = w.get("routes") or {}
    if rs:
        out.append("找到它的：" + "、".join(f"{_ROUTE_NAME.get(k, k)}第{v}" for k, v in
                                       sorted(rs.items(), key=lambda kv: kv[1])))
    if w.get("anchors"):
        out.append("对上的词：" + "、".join(w["anchors"][:4]))
    elif w.get("cover"):
        out.append(f"字面重合 {w['cover']:.0%}")
    if w.get("cos") is not None:
        out.append(f"意思相近 {w['cos']:.2f}")
    if w.get("mood", 1) > 1:
        out.append("心情跟它一致，往前排了一点")
    if w.get("conf", 1) < 1:
        out.append("不是亲口说的，往后排了一点")
    return out


def recall_preview(p, owner: str, q: str, ctx: List[str], qv=None) -> Dict[str, Any]:
    """跟注入时一样的检索（别名、同义词、上下文、门槛、去重复），只读，不加固。"""
    if not (p.memory_enabled and p.store):
        return {"q": q, "hits": [], "below": [], "threshold": 0}
    st = p.store
    q = (q or "").strip()[:120]
    if not q:
        return {"q": q, "hits": [], "below": [], "threshold": p.recall_threshold}
    try:
        q2 = st.alias_expand(q, owner)
    except Exception:
        q2 = q
    try:
        syn = st.synonym_expand(q2, owner)
    except Exception:
        syn = []
    ctx = [str(x)[:200] for x in (ctx or []) if str(x).strip()][-4:]
    kw = dict(extra_queries=syn, context=ctx if p.recall_context else None, explain=True)
    hits = st.search(q2, owner, p.inject_top_k, qv, None, min_rel=p.recall_threshold,
                     diverse=p.recall_diverse, **kw)
    got = {h["id"] for h in hits}
    near = [h for h in st.search(q2, owner, 8, qv, None, min_rel=0.0, **kw) if h["id"] not in got][:5]

    def row(h, passed):
        r = _mem_row(h)
        w = h.get("_why") or {}
        r.update({"score": h.get("_score"), "rel": w.get("rel"), "why": _why_text(w), "passed": passed})
        if not passed:
            r["why"].append(f"相关度 {float(w.get('rel') or 0):.2f}，没到门槛 {p.recall_threshold:.2f}"
                            if float(w.get("rel") or 0) < p.recall_threshold else "过了门槛，但前面已经满了")
        return r
    return {"q": q, "expanded": q2 if q2 != q else "", "context_used": bool(ctx), "threshold": p.recall_threshold,
            "limit": p.inject_top_k, "vector": qv is not None,
            "hits": [row(h, True) for h in hits], "below": [row(h, False) for h in near]}


_ACTIONS = ("edit", "delete", "hide", "show", "lock", "unlock", "pin", "unpin", "restore")


def memory_edit(p, owner: str, mid: int, action: str, text: str = "", vec=None) -> Dict[str, Any]:
    if not (p.memory_enabled and p.store):
        return {"ok": False, "message": "记忆层关着"}
    st = p.store
    if action == "restore":
        c = st._conn()
        try:
            row = c.execute("SELECT owner, status FROM memories WHERE id=?", (int(mid),)).fetchone()
        finally:
            c.close()
        if not row or row[0] != owner or row[1] != "deleted":
            return {"ok": False, "message": f"回收站里没有 #{mid}"}
        ok = st.restore(int(mid), owner)
        after = st.get(int(mid))
        return {"ok": bool(ok), "message": "恢复了" if ok else "没恢复成",
                "memory": _mem_row(after) if ok and after else None}
    m = st.get(int(mid))
    if not m or m.get("owner") != owner or m.get("status") != "active":
        return {"ok": False, "message": f"没有 #{mid}"}
    if action in ("edit", "delete") and m.get("locked"):
        return {"ok": False, "message": "锁住了，先解锁再改"}
    if action == "edit":
        text = (text or "").strip()
        if not text:
            return {"ok": False, "message": "新说法是空的"}
        if len(text) > 200:
            return {"ok": False, "message": "太长了（最多 200 字）"}
        ok = st.update_text(int(mid), owner, text, vec, p.emb_model if vec else "")
        msg = "改好了，旧说法留在修改记录里" + ("" if vec else "（向量之后补）")
    elif action == "delete":
        ok = st.delete(int(mid), owner)
        msg = "删了，进了回收站（/记忆 回收站 能找回）"
    elif action in ("hide", "show"):
        ok = st.set_hidden(int(mid), owner, action == "hide")
        msg = "藏起来了：不会再被想起，库里还在" if action == "hide" else "不藏了"
    elif action in ("lock", "unlock"):
        ok = st.set_locked(int(mid), owner, action == "lock")
        msg = "锁上了：自动整理改不了它、也不会忘" if action == "lock" else "解锁了"
    elif action in ("pin", "unpin"):
        ok = st.set_pinned(int(mid), owner, action == "pin")
        msg = "置顶了：每轮都会想起" if action == "pin" else "取消置顶"
    else:
        return {"ok": False, "message": "不认识的操作"}
    after = st.get(int(mid))
    return {"ok": bool(ok), "message": msg if ok else "没改成", "memory": _mem_row(after) if after and
            after.get("status") == "active" else None}


# ─────────────────────────────── v5.9 她的设定和日子（面板上看、改）
_SF_CAT = {"like": "喜欢", "dislike": "不喜欢", "fear": "怕", "habit": "习惯", "past": "过去", "origin": "老家", "ident": "身份"}


def _lore_row(e: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": int(e["id"]), "keys": list(e.get("keys") or []), "secondary": list(e.get("secondary") or []),
            "logic": e.get("logic") or "任一", "content": safe_text(e.get("content") or ""),
            "constant": bool(e.get("constant")), "enabled": bool(e.get("enabled", True)),
            "priority": int(e.get("priority") or 10), "sticky": int(e.get("sticky", -1)),
            "comment": e.get("comment") or "", "source": e.get("source") or "",
            "suspicious": bool(looks_like_instruction(e.get("content") or ""))}


def extras(p, owner: str) -> Dict[str, Any]:
    """面板「她的设定和日子」：一次读齐。关于他、纪念日、约定按人；她自己说过的、设定书是全局的。"""
    now = time.time()
    out: Dict[str, Any] = {"owner": owner, "me": p.me, "you": p.you}
    # 关于他
    pk = p._about_for(owner, True) if (p.memory_enabled and p.store) else {}
    out["about"] = {"enabled": bool(getattr(p, "about_enabled", False)),
                    "facts": [{"id": f["id"], "text": safe_text(f["text"]), "kind": KIND_NAME.get(f["kind"], f["kind"])}
                              for f in pk.get("facts") or []],
                    "events": [{"id": e["id"], "text": safe_text(e["text"]), "ago": _ago(e["created_at"], now)}
                               for e in pk.get("events") or []],
                    "insight": ({"id": pk["insight"]["id"], "text": safe_text(pk["insight"]["text"])}
                                if pk.get("insight") else None)}
    # 她自己说过的
    sf = getattr(p, "_self_facts", None)
    rows = []
    if sf is not None:
        for x in sorted(sf.active(), key=lambda x: (-int(x.get("n") or 1), -float(x.get("last") or 0))):
            rows.append({"id": int(x["id"]), "text": safe_text(x["text"]), "cat": _SF_CAT.get(x["cat"], x["cat"]),
                         "n": int(x.get("n") or 1), "was": safe_text(x.get("was") or ""),
                         "ago": _ago(float(x.get("last") or now), now)})
    out["self_facts"] = {"enabled": bool(getattr(p, "self_facts_enabled", False)), "items": rows}
    # 设定书
    book = p.lore
    try:
        book.reload()
    except Exception:
        pass
    out["lore"] = {"enabled": bool(p.lore_enabled), "budget": p.lore_budget, "char": p._lore_char(),
                   "error": book.error, "path": str(book.path),
                   "entries": [_lore_row(e) for e in sorted(book.entries, key=lambda e: int(e["id"]))]}
    # 纪念日
    dd, met = p._days_for(owner, True) if p.store else (daysmod.Days(), 0.0)
    t = time.localtime(now)
    import datetime as _dt
    today = _dt.date(t.tm_year, t.tm_mon, t.tm_mday)
    items = []
    for e in dd.items:
        k, occ = daysmod.next_occurrence(e, today)
        items.append({"id": int(e["id"]), "name": safe_text(e["name"]), "kind": e.get("kind") or "",
                      "label": daysmod.day_label(e), "cal": e.get("cal", "公历"),
                      "in": None if k >= 10 ** 5 else int(k),
                      "next": None if k >= 10 ** 5 else f"{occ.year}-{occ.month:02d}-{occ.day:02d}",
                      "say": daysmod.describe(e, k, occ, p.you) if k < 10 ** 5 else ""})
    items.sort(key=lambda r: (r["in"] is None, r["in"] if r["in"] is not None else 0))
    lu = daysmod.solar_to_lunar(today)
    met_n = (today - _dt.date(*time.localtime(met)[:3])).days + 1 if met else 0
    out["days"] = {"enabled": bool(p.days_enabled), "items": items, "today": daysmod.today_line(now),
                   "lunar": daysmod.lunar_name(lu[1], lu[3], lu[2]) if lu else "",
                   "met": time.strftime("%Y-%m-%d", time.localtime(met)) if met else "", "met_n": met_n}
    # 约定
    proms = []
    if p.store:
        for r in p.store.promise_list(owner, "open", 30):
            due = float(r["due_at"] or 0)
            proms.append({"id": int(r["id"]), "text": safe_text(r["text"]),
                          "due": time.strftime("%m-%d %H:%M", time.localtime(due)) if due else "",
                          "say": ("已经过了" if due and due < now else due_label(due, now)) if due else "没写时间",
                          "late": bool(due and due < now)})
    out["promises"] = proms
    out["life"] = life_view(p, now)
    return out


def life_view(p, now: Optional[float] = None) -> Dict[str, Any]:
    """v5.10 她的一天：今天的作息、她今天说过的、她这会儿会看到的那几句。跟谁聊都是同一个她，不分人。"""
    now = now if now is not None else time.time()
    L = getattr(p, "_life", None)
    if L is None:
        return {"enabled": False, "missing": True}
    slots, src = p._life_slots()
    hol = p._life_holiday(now)
    lt = time.localtime(now - 4 * 3600)
    said = [{"id": int(x.get("id") or 0), "ts": float(x.get("ts") or 0), "time": time.strftime("%H:%M", time.localtime(float(x.get("ts") or 0))),
             "cat": lifemod.CATS.get(x.get("cat"), x.get("cat")), "text": safe_text(x.get("text") or "")}
            for x in reversed(L.said)]
    fp = p._data_dir / "life.md"
    return {"enabled": bool(p.life_enabled), "source": src, "profile": p.life_profile,
            "guess": lifemod.guess_profile(p._text or ""), "profiles": list(lifemod.PROFILE_NAMES),
            "day": time.strftime("%m月%d日", lt), "rest": lifemod.is_rest_day(now, hol), "holiday": hol,
            "rerolled": L.salt.startswith("reroll:"),
            "plan": L.plan_rows(now, slots, hol), "said": said,
            "sees": p._life_lines("在干嘛", now)[0], "sees_idle": p._life_lines("", now)[0],
            "has_file": fp.exists(), "text": lifemod.to_text(slots),
            "cats": [{"key": k, "name": v} for k, v in lifemod.CATS.items()]}


def _owned(p, owner: str, mid: int) -> bool:
    m = p.store.get(int(mid)) if p.store else None
    return bool(m and m.get("owner") == owner and m.get("status") == "active")


def extras_edit(p, owner: str, b: Dict[str, Any]) -> Dict[str, Any]:
    """面板上的修改。b = {kind, action, ...}。返回 {ok, message}。都在 cmd 车道里跑；落库照插件的老规矩走 bg 车道。"""
    kind, action = str(b.get("kind") or ""), str(b.get("action") or "")

    def num(k):
        try:
            return int(b.get(k))
        except (TypeError, ValueError):
            return None

    def txt(k, n=200):
        return str(b.get(k) or "").strip()[:n]

    if kind == "about":
        mid = num("id")
        if mid is None or not _owned(p, owner, mid):
            return {"ok": False, "message": "没有这条记忆"}
        if action == "boost":
            ok = p.store.set_weight(mid, owner, 0.9)
            msg = "以后这条一定在「关于他」里"
        elif action == "unboost":
            ok = p.store.set_weight(mid, owner, 0.5)
            msg = "恢复成普通的重要度"
        elif action == "hide":
            ok = p.store.set_hidden(mid, owner, True)
            msg = "藏起来了：不会再被想起，也不在「关于他」里（记忆库里能取消）"
        else:
            return {"ok": False, "message": "不认识的操作"}
        p._about_cache.pop(owner, None)
        return {"ok": bool(ok), "message": msg if ok else "没改成"}

    if kind == "self":
        sf = p._self_facts
        if action == "delete":
            i = num("id")
            ok = i is not None and sf.remove(i)
            msg = "删了：不再提醒她" if ok else "没有这条"
        elif action == "add":
            t = txt("text", 40)
            if not t:
                return {"ok": False, "message": "写一句她会说的话，比如：我怕打雷"}
            if not t.startswith("我"):
                t = "我" + t
            done = sf.observe(t, persona="")
            if not done:
                return {"ok": False, "message": "这句认不出是关于她自己、长期成立的说法（比如「我喜欢草莓」「我老家在苏州」「我是双子座」）"}
            what, e = done[0]
            ok, msg = True, {"新": "记下了", "又说": "以前就记过，加固了一次", "改口": f"记下了，旧的「{e.get('was')}」作废"}[what]
        else:
            return {"ok": False, "message": "不认识的操作"}
        if ok:
            p._bg(p.store.state_set, "self_facts", sf.dump(), key="self_facts")
        return {"ok": bool(ok), "message": msg}

    if kind == "lore":
        book = p.lore
        book.reload()
        if action == "test":
            q = txt("q", 200)
            got = book.match(q, [], {}, recursive=True) if q else []
            return {"ok": True, "message": "", "hits": [{"id": int(e["id"]), "why": why} for e, why in got],
                    "const": [int(e["id"]) for e in book.constant_entries()]}
        if action in ("add", "update"):
            content = txt("content", loremod.MAX_CONTENT)
            keys = b.get("keys") or []
            constant = bool(b.get("constant"))
            if not content:
                return {"ok": False, "message": "内容是空的"}
            if not constant and not loremod._clean_keys(keys):
                return {"ok": False, "message": "要有关键词（或者勾上「常驻」）"}
            fields = dict(secondary=b.get("secondary") or [], logic=b.get("logic") if b.get("logic") in loremod.LOGICS else "任一",
                          # v5.17.2.5 填的不是数字时以前直接 500，现在按默认值
                          constant=constant, priority=max(0, min(num("priority") if num("priority") is not None else 10, 100)),
                          sticky=max(-1, min(num("sticky") if num("sticky") is not None else -1, 20)))
            if action == "add":
                i = book.add(loremod.new_entry(keys, content, source="面板", **fields))
                if not i:
                    return {"ok": False, "message": "没加上：跟已有的一样，或者满 500 条了"}
                msg = f"加了 #{i}"
            else:
                i = num("id")
                if i is None or not book.get(i):
                    return {"ok": False, "message": "没有这条"}
                book.set(i, keys=keys, content=content, secondary=loremod._clean_keys(fields["secondary"]),
                         logic=fields["logic"], constant=constant, priority=fields["priority"], sticky=fields["sticky"])
                msg = f"#{i} 改好了"
            book.save()
            warn = "（这条像在给模型下指令，确定要留着吗）" if looks_like_instruction(content) else ""
            return {"ok": True, "message": msg + warn, "id": i}
        i = num("id")
        if i is None or not book.get(i):
            return {"ok": False, "message": "没有这条"}
        if action == "delete":
            book.remove(i)
            msg = f"#{i} 删了"
        elif action in ("enable", "disable"):
            book.set(i, enabled=(action == "enable"))
            msg = f"#{i} " + ("打开了" if action == "enable" else "关掉了")
        else:
            return {"ok": False, "message": "不认识的操作"}
        book.save()
        return {"ok": True, "message": msg}

    if kind == "days":
        if not p.store:
            return {"ok": False, "message": "记忆层关着"}
        if action == "add":
            sd = daysmod.split_day(txt("text", 60))
            if not sd["m"] or not sd["name"]:
                return {"ok": False, "message": "写成「名字 日期」：他生日 1998-03-14 · 在一起 2024-05-20 · 妈妈生日 农历腊月初九"}
            dd, _ = p._days_for(owner, fresh=True)
            i = dd.add(sd["name"], (sd["y"], sd["m"], sd["d"]), cal=sd["cal"], leap=sd["leap"])
            if not i:
                return {"ok": False, "message": "没记上：最多 50 个"}
            p._days_commit(owner, dd)
            return {"ok": True, "message": f"记下了 #{i}"}
        if action == "delete":
            i = num("id")
            dd, _ = p._days_for(owner, fresh=True)
            if i is None or not dd.remove(i):
                return {"ok": False, "message": "没有这个"}
            p._days_commit(owner, dd)
            return {"ok": True, "message": f"#{i} 删了"}
        if action == "met":
            dt_ = daysmod.parse_date(txt("date", 20))
            if not dt_ or not dt_[0]:
                return {"ok": False, "message": "要带年份：2024-05-20"}
            try:
                ts = time.mktime((dt_[0], dt_[1], dt_[2], 12, 0, 0, 0, 0, -1))
            except (OverflowError, ValueError):
                return {"ok": False, "message": "这个日期算不了"}
            if ts > time.time():
                return {"ok": False, "message": "这天还没到"}
            dd, _ = p._days_for(owner)
            p._days_cache[owner] = (time.time(), dd, ts)
            p._bg(p.store.state_set, "met:" + owner, str(ts), key="met:" + owner)
            return {"ok": True, "message": f"从 {dt_[0]}-{dt_[1]:02d}-{dt_[2]:02d} 算起"}
        return {"ok": False, "message": "不认识的操作"}

    if kind == "promise":
        if not p.store:
            return {"ok": False, "message": "记忆层关着"}
        if action == "add":
            t = txt("text", 80)
            if not t:
                return {"ok": False, "message": "写一下答应了什么，可以带时间：周六下午陪他去看电影"}
            due = parse_due(txt("due", 40) or t)
            pid = p.store.promise_add(safe_text(t), owner, due)
            return {"ok": bool(pid), "message": (f"记下了 #{pid}" + (f"（{due_label(due)}）" if due else "（没认出时间）"))
                    if pid else "没记上"}
        if action == "done":
            i = num("id")
            ok = i is not None and p.store.promise_done(i, owner)
            return {"ok": bool(ok), "message": f"#{i} 兑现了" if ok else "没有这个"}
        return {"ok": False, "message": "不认识的操作"}

    if kind == "life":
        return _life_edit(p, action, b, txt, num)

    return {"ok": False, "message": "不认识的类别"}


def _life_edit(p, action: str, b: Dict[str, Any], txt, num) -> Dict[str, Any]:
    """v5.10 她的一天：换一份 / 改身份 / 替她补一句 / 删一句 / 清空 / 存 life.md / 删 life.md。"""
    L = getattr(p, "_life", None)
    if L is None or not p.store:
        return {"ok": False, "message": "记忆层关着"}
    now = time.time()

    def save_state():
        p._bg(p.store.state_set, lifemod.Life.KEY, L.dump(), key="life")

    if action == "reroll":
        L.reroll(now)
        save_state()
        return {"ok": True, "message": "今天换了一份（明天回到按日期排的）"}
    if action == "profile":
        v = txt("profile", 10)
        if v not in lifemod.PROFILE_NAMES:
            return {"ok": False, "message": "身份只能是：" + " / ".join(lifemod.PROFILE_NAMES)}
        p.life_profile = v
        try:
            p.config["life_profile"] = v            # 跟插件设置里的是同一项
            if hasattr(p.config, "save_config"):
                p.config.save_config()
        except Exception:
            pass
        p._bg(p.store.state_set, "life_profile", v, key="life_profile")
        tip = "（life.md 在的时候按 life.md 排，身份不起作用）" if (p._data_dir / "life.md").exists() else ""
        return {"ok": True, "message": f"按「{v}」排" + (f"（猜的是{lifemod.guess_profile(p._text or '')}）" if v == "自动" else "") + tip}
    if action == "add":
        cat, t = txt("cat", 10), safe_text(txt("text", 20))
        if cat not in lifemod.CATS:
            return {"ok": False, "message": "类别不对"}
        if not t:
            return {"ok": False, "message": "写一下：在追剧 · 在图书馆 · 午饭吃了牛肉面"}
        if looks_like_instruction(t):
            return {"ok": False, "message": "这句像在给模型下指令，没记"}
        L.add(cat, t, now)
        save_state()
        return {"ok": True, "message": "记下了：两小时内她会照着说" if cat != "ate" else "记下了：今天问起都照这个说"}
    if action == "delete":
        sid = num("id")
        if sid is None:
            return {"ok": False, "message": "没有这句"}
        ok = L.remove(sid)
        if ok:
            save_state()
        return {"ok": ok, "message": "删了" if ok else "没有这句"}
    if action == "clear":
        n = L.clear()
        save_state()
        return {"ok": True, "message": f"清掉了 {n} 句" if n else "本来就没有"}
    fp = p._data_dir / "life.md"
    if action == "save_file":
        raw = str(b.get("text") or "")[:8000]
        parsed = lifemod.parse_life(raw)
        if not parsed:
            return {"ok": False, "message": "一行也没认出来。一行一个时段：8:00-12:00 上课 / 自习（只写开始时间也行）"}
        both = parsed.get("rest") != parsed.get("work")
        auto0 = lambda v: sum(1 for a, _, acts in v if not ((a == "0:00" and acts == ("在睡觉",))
                                                             or acts == ("没什么事，在歇着",)))   # 自动补的不算
        n = auto0(parsed.get("work") or []) + (auto0(parsed.get("rest") or []) if both else 0)
        tmp = fp.with_name("life.md.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(raw.rstrip() + "\n")
            tmp.replace(fp)
        except OSError as exc:
            return {"ok": False, "message": f"写不进去：{exc}"}
        p._life_file = (None, {})          # 下次读的时候重新解析
        return {"ok": True, "message": f"存好了 life.md：认出 {n} 个时段" + ("（工作日、周末各一份）" if both else "（每天都用这一份）")}
    if action == "delete_file":
        if not fp.exists():
            return {"ok": False, "message": "本来就没有 life.md"}
        try:
            fp.replace(fp.with_name("life.md.bak"))
        except OSError as exc:
            return {"ok": False, "message": f"删不掉：{exc}"}
        p._life_file = (None, {})
        return {"ok": True, "message": "删了（留了一份 life.md.bak），回到按身份排"}
    return {"ok": False, "message": "不认识的操作"}


def diag(p) -> Dict[str, Any]:
    """v5.5：面板上的「运行状况」：数据库、索引、最近的问题（出在哪一行）。不含记忆内容。"""
    try:
        from . import commands as sc
    except ImportError:  # pragma: no cover
        import commands as sc  # type: ignore
    checks = [{"mark": m_, "name": n_, "detail": d_} for m_, n_, d_ in (sc.db_checks(p.store) if p.store else [])]
    probs = [{"ago": sc.ago(r["last"]), "n": r["n"], "level": r["level"], "where": r["where"], "msg": safe_text(r["msg"])}
             for r in JOURNAL.recent(10, time.time() - 3 * 86400)]
    return {"version": VERSION, "checks": checks, "problems": probs, "by": sc.budget_by(p), "runtime": runtime(p)}


def live(p, owner: str) -> Dict[str, Any]:
    return {"ts": time.time(), "heart": heart(p, owner), "runtime": runtime(p)}


# ─────────────────────────────── v5.16 实时脑图（参考 BigFatFish 的 /brain：她用到哪块记忆，哪块脑区和光点就亮）
# 光点 = 真实的记忆 / 约定 / 人和物；轨迹只在插件内存里留一小时、只有编号，这里按编号现取原文，删了的写「已删除」。
# 不做回放。

def _brain_items(p, owner: str, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    refs = []
    for r in rows:
        refs += [x for x in (r.get("refs") or "").split(",") if x]
    texts = p.store.brain_texts(owner, refs) if refs else {}
    out = []
    for r in rows:
        rs = [x for x in (r.get("refs") or "").split(",") if x]
        items = []
        for x in rs[:8]:
            if x in texts:
                t = texts[x]
                items.append({"k": x, "t": safe_text(t)[:60] if t is not None else None})
        out.append({"id": int(r["id"]), "ts": float(r["ts"]), "r": r["region"], "refs": rs, "n": int(r.get("n") or 0),
                    "tag": safe_text(r.get("tag") or ""), "items": items})
    return out


def _brain_rows(p, owner: str, since: float, limit: int) -> List[Dict[str, Any]]:
    fn = getattr(p, "brain_since", None)
    return fn(owner, since, limit) if callable(fn) else []


def brain(p, owner: str) -> Dict[str, Any]:
    """脑图开场：光点（真实的记忆、约定、人和物、她自己说过的）+ 光点之间的线（关系、记忆挂着的人和物）
    + 最近半小时她用到了哪些（页面拿来让常用的脑区先淡淡亮着）+ 几个总数。"""
    if not (p.memory_enabled and p.store):
        return {"points": [], "links": [], "events": [], "now": time.time(), "on": False, "stats": {}}
    now = time.time()
    st = p.store
    pts = st.brain_points(owner, 600)
    for x in pts:
        x["kind"] = x.get("kind") or ""
        x["t"] = safe_text(x.get("t") or "")
    # 她自己说过的（自述），放在「自我」
    try:
        for f in (p._self_facts.active() if getattr(p, "self_facts_enabled", False) else [])[:60]:
            pts.append({"k": f"s{int(f.get('id') or 0)}", "kind": "self", "w": min(0.8, 0.35 + 0.08 * int(f.get("n") or 1)),
                        "s": 0.7, "at": float(f.get("first") or 0), "use": float(f.get("last") or 0),
                        "t": safe_text(str(f.get("text") or ""))[:48]})
    except Exception:
        pass
    links: List[Dict[str, Any]] = []
    c = st._conn()
    try:
        eid = {r[1]: r[0] for r in c.execute("SELECT id, name FROM entities WHERE owner=?", (owner,)).fetchall()}
        have = {x["k"] for x in pts}
        for s_, rel, d_, inv in c.execute("SELECT src, rel, dst, invalid_at FROM relations WHERE owner=?"
                                          " ORDER BY invalid_at IS NOT NULL, valid_at DESC LIMIT 300", (owner,)):
            a_, b_ = eid.get(s_), eid.get(d_)
            if a_ and b_ and f"e{a_}" in have and f"e{b_}" in have:
                links.append({"a": f"e{a_}", "b": f"e{b_}", "kind": "rel", "rel": safe_text(rel)[:12], "past": inv is not None})
        for mid, en in c.execute("SELECT me.memory_id, me.entity_id FROM memory_entities me JOIN entities e ON e.id=me.entity_id"
                                 " WHERE e.owner=? LIMIT 800", (owner,)):
            if f"m{mid}" in have and f"e{en}" in have:
                links.append({"a": f"m{mid}", "b": f"e{en}", "kind": "ment"})
        nrel = int(c.execute("SELECT COUNT(*) FROM relations WHERE owner=? AND invalid_at IS NULL", (owner,)).fetchone()[0])
    finally:
        c.close()
    n_mem = sum(1 for x in pts if x["k"].startswith("m"))
    stats = {"memories": int(st.count(owner)) if hasattr(st, "count") else n_mem, "shown": n_mem,
             "entities": sum(1 for x in pts if x["k"].startswith("e")), "relations": nrel,
             "promises": sum(1 for x in pts if x["k"].startswith("p")), "self": sum(1 for x in pts if x["k"].startswith("s"))}
    ev = _brain_items(p, owner, _brain_rows(p, owner, now - 1800, 120))
    return {"points": pts, "links": links[:900], "events": ev, "now": now, "on": bool(getattr(p, "brain_map", True)),
            "me": p.me, "you": p.you, "stats": stats, "mode": "基础" if getattr(p, "basic", False) else "完整"}


_KIND_CN = {"episodic": "经历", "semantic": "事实", "preference": "偏好", "taboo": "忌讳", "address": "称呼",
            "habit": "习惯", "core": "底线", "catchphrase": "口头禅", "reflection": "体会"}


def _curve(st, m: Dict[str, Any], days: int = 60) -> List[List[float]]:
    """这条记忆接下来 days 天会淡成什么样：照库里真的衰减规则一天天算（没人提起它的话）。"""
    try:
        from . import store as _sm
    except ImportError:  # pragma: no cover
        import store as _sm  # type: ignore
    imp = float(m.get("importance") or 0.5)
    wgt = m.get("weight")
    now = time.time()
    created = float(m.get("created_at") or now)
    out = [[0.0, round(imp, 4)]]
    if imp >= _sm.PROTECTED or (wgt is not None and float(wgt) >= _sm.PROTECTED):
        return [[float(d), round(imp, 4)] for d in range(0, days + 1, 2)]
    for d in range(1, days + 1):
        age = (now - created) / 86400.0 + d
        if age >= _sm.FRESH_HOURS / 24.0:
            rate = _sm.decay_rate(imp, age, int(m.get("access_count") or 0), m.get("last_access_at"),
                                  m.get("sentiment"), m.get("arousal"))
            if rate > 0:
                imp = max(_sm.FLOOR, imp - min(imp * rate, _sm.MAX_DAILY_DROP))
        if d % 2 == 0:
            out.append([float(d), round(imp, 4)])
    return out


def brain_node(p, owner: str, key: str) -> Dict[str, Any]:
    """点开脑图上的一个光点：m 记忆 / p 约定 / e 人和物 / s 她自己说过的。"""
    key = str(key or "")
    if not (p.memory_enabled and p.store) or len(key) < 2 or not key[1:].isdigit():
        return {"ok": False}
    st, k, i = p.store, key[0], int(key[1:])
    if k == "m":
        m = st.get(i)
        if not m or m.get("owner") != owner:
            return {"ok": False, "gone": True}
        c = st._conn()
        try:
            ents = [r[0] for r in c.execute("SELECT e.name FROM memory_entities me JOIN entities e ON e.id=me.entity_id"
                                            " WHERE me.memory_id=? LIMIT 8", (i,))]
            rels = [{"s": r[0], "rel": safe_text(r[1]), "t": r[2], "past": r[3] is not None} for r in c.execute(
                "SELECT src, rel, dst, invalid_at FROM relations WHERE memory_id=? LIMIT 8", (i,))]
        finally:
            c.close()
        return {"ok": True, "k": key, "type": "memory", "text": safe_text(m.get("text") or ""),
                "kind": _KIND_CN.get(m.get("kind"), m.get("kind") or ""), "phase": phase_of(float(m.get("importance") or .5)),
                "strength": round(float(m.get("importance") or 0), 3), "weight": round(float(m.get("weight") or 0), 3),
                "ago": _ago(m.get("created_at") or 0), "used": _ago(m["last_access_at"]) if m.get("last_access_at") else "",
                "uses": int(m.get("access_count") or 0), "conf": m.get("confidence") or "", "source": m.get("source") or "",
                "quote": safe_text(m.get("quote") or "")[:120], "hooks": [h for h in str(m.get("hooks") or "").split(",") if h][:6],
                "pinned": bool(m.get("pinned")), "locked": bool(m.get("locked")),
                "entities": ents, "relations": rels, "curve": _curve(st, m),
                "protected": len({x[1] for x in _curve(st, m, 6)}) == 1}
    if k == "p":
        c = st._conn()
        try:
            r = c.execute("SELECT text, due_at, status, created_at FROM promises WHERE id=? AND owner=?", (i, owner)).fetchone()
        finally:
            c.close()
        if not r:
            return {"ok": False, "gone": True}
        return {"ok": True, "k": key, "type": "promise", "text": safe_text(r[0]), "status": "没兑现" if r[2] == "open" else "做到了",
                "due": time.strftime("%m-%d %H:%M", time.localtime(r[1])) if r[1] else "", "ago": _ago(r[3] or 0)}
    if k == "e":
        c = st._conn()
        try:
            r = c.execute("SELECT name FROM entities WHERE id=? AND owner=?", (i, owner)).fetchone()
        finally:
            c.close()
        if not r:
            return {"ok": False, "gone": True}
        d = entity(p, owner, r[0])
        return dict(d, ok=True, k=key, type="entity", text=d.get("name") or r[0])
    if k == "s":
        f = next((x for x in (p._self_facts.active() if hasattr(p, "_self_facts") else []) if int(x.get("id") or -1) == i), None)
        if not f:
            return {"ok": False, "gone": True}
        return {"ok": True, "k": key, "type": "self", "text": safe_text(str(f.get("text") or "")), "times": int(f.get("n") or 1),
                "ago": _ago(f.get("first") or 0), "was": safe_text(str(f.get("was") or ""))}
    return {"ok": False}


def brain_events(p, owner: str, since: float) -> Dict[str, Any]:
    """实时：since 之后她又用到了什么（页面每 3 秒问一次）。"""
    if not (p.memory_enabled and p.store):
        return {"events": [], "now": time.time()}
    return {"events": _brain_items(p, owner, _brain_rows(p, owner, since, 200)), "now": time.time()}


# ─────────────────────────────── 注册到 AstrBot
def _query(name: str, default: str = "") -> str:
    try:
        from astrbot.api.web import request  # AstrBot ≥ v4.24
        return str(request.query.get(name, default) or default)
    except Exception:
        try:
            from quart import request as qreq  # 老的兼容层
            return str(qreq.args.get(name, default) or default)
        except Exception:
            return default


async def _body() -> Dict[str, Any]:
    """POST 的 JSON。AstrBot 的 request 跟 Quart 兼容：get_json() / json 可能是协程也可能是属性，都试一遍。"""
    req = None
    try:
        from astrbot.api.web import request as req  # AstrBot ≥ v4.24
    except Exception:
        try:
            from quart import request as req  # 老的兼容层
        except Exception:
            return {}
    for name in ("get_json", "json"):
        attr = getattr(req, name, None)
        if attr is None:
            continue
        try:
            v = attr() if callable(attr) else attr
            if hasattr(v, "__await__"):
                v = await v
            if isinstance(v, dict):
                return v
        except Exception:
            continue
    return {}


def _json(data: Any):
    try:
        from astrbot.api.web import json_response
        return json_response(data)
    except Exception:
        return data   # 文档：直接返回 dict 也可以


def _error(msg: str, code: int = 400):
    try:
        from astrbot.api.web import error_response
        return error_response(msg, status_code=code)
    except Exception:
        return {"status": "error", "message": msg}, code


POST_ENDPOINTS = {"memory_edit", "extras_edit"}


def make_handlers(p, query=None, body=None) -> Dict[str, Any]:
    """endpoint → async handler。单独拿出来，测试可以直接调（query / body 可以换成假的取参函数）。"""
    _query = query or globals()["_query"]
    _body_fn = body or globals()["_body"]

    async def _run(fn, *a):
        return await p.rt.cmd.run(fn, p, *a)

    async def h_owners():
        return _json(await _run(owners))

    async def h_overview():
        return _json(await _run(overview, _query("owner")))

    async def h_heart():
        return _json(await _run(heart, _query("owner")))

    async def h_graph():
        return _json(await _run(graph, _query("owner")))

    async def h_entity():
        name = _query("name")
        if not name:
            return _error("缺少 name")
        return _json(await _run(entity, _query("owner"), name))

    async def h_live():
        try:
            from astrbot.api.web import stream_response
        except Exception:
            return _error("这个版本的 AstrBot 不支持实时推送，页面会改成定时刷新", 501)
        owner = _query("owner")

        async def gen():
            for _ in range(1800):          # 一小时后断开，页面会自己重连
                try:
                    snap = await _run(live, owner)
                    yield "data: " + json.dumps(snap, ensure_ascii=False) + "\n\n"
                except Exception as exc:   # 插件重载时车道已关
                    yield "event: error\ndata: " + json.dumps({"message": str(exc)}) + "\n\n"
                    return
                await asyncio.sleep(2.0)
        return stream_response(gen())

    async def h_diag():
        return _json(await _run(diag))

    async def h_brain():
        return _json(await _run(brain, _query("owner")))

    async def h_brain_node():
        return _json(await _run(brain_node, _query("owner"), _query("k")))

    async def h_brain_events():
        try:
            since = float(_query("since", "0") or 0)
        except ValueError:
            since = 0.0
        return _json(await _run(brain_events, _query("owner"), since))

    async def h_memories():
        try:
            page = int(_query("page", "1") or 1)
        except ValueError:
            page = 1
        return _json(await _run(memories, _query("owner"), _query("q"), page, 20, _query("trash") in ("1", "true")))

    async def h_recall():
        q = _query("q")
        if not q:
            return _error("缺少 q")
        ctx = [x for x in (_query("ctx") or "").split("\n") if x.strip()]
        qv = None
        if not p.basic and p.memory_enabled and p.store:
            try:
                qv = await p._query_vec(q)
            except Exception:
                qv = None
        return _json(await _run(recall_preview, _query("owner"), q, ctx, qv))

    async def h_memory_edit():
        b = await _body_fn()
        g = lambda k: b.get(k) if b.get(k) not in (None, "") else _query(k)  # noqa: E731
        try:
            mid = int(g("id"))
        except (TypeError, ValueError):
            return _error("缺少 id")
        action = str(g("action") or "")
        if action not in _ACTIONS:
            return _error("不认识的操作")
        text = str(g("text") or "")
        vec = None
        if action == "edit" and not p.basic and text.strip():
            try:
                vec = await p._query_vec(text.strip())
            except Exception:
                vec = None
        return _json(await _run(memory_edit, str(g("owner") or ""), mid, action, text, vec))

    async def h_extras():
        return _json(await _run(extras, _query("owner")))

    async def h_extras_edit():
        b = await _body_fn()
        if not isinstance(b, dict):
            return _error("要 JSON")
        owner = str(b.get("owner") or _query("owner") or "")
        return _json(await _run(extras_edit, owner, b))

    return {"owners": h_owners, "overview": h_overview, "heart": h_heart, "graph": h_graph,
            "entity": h_entity, "live": h_live, "memories": h_memories, "recall": h_recall, "diag": h_diag,
            "memory_edit": h_memory_edit, "extras": h_extras, "extras_edit": h_extras_edit,
            "brain": h_brain, "brain_events": h_brain_events, "brain_node": h_brain_node}


def register(p, context) -> int:
    reg = getattr(context, "register_web_api", None)
    if not callable(reg):
        return 0
    n = 0
    for ep, fn in make_handlers(p).items():
        try:
            reg(f"/{PLUGIN_NAME}/{ep}", fn, ["POST"] if ep in POST_ENDPOINTS else ["GET"],
                f"常驻自我块面板：{ep}")
            n += 1
        except Exception as exc:
            logger.warning("[self_block] 注册面板接口 %s 失败：%s", ep, exc)
    return n
