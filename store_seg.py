"""v5.17.2 原话存档（记忆的第 ② 层）：聊过的原话按「段」存下来，只查不注入。

- 一段 = 同一个人连着聊的一阵子：隔了 seg_gap 分钟没说话、或者这段太长（60 句 / 6000 字）就另起一段
- 每段：原话（「他：…」「我：…」一行一句）、一句摘要（整理那次顺便写，不另外调模型）、一个向量（int8）
- 检索：全文（FTS5 trigram）+ 向量（int8 余弦，全量扫这个人的段）两路，按名次合并
- 事实记忆的 seg_id 指向它出自哪一段：/记忆 溯 能翻回原话，整理抽错了可以拿原话重来
- /忘掉我 一起删；archive_keep_days 天前的段自动删（0 = 一直留着）

由 store.MemoryStore 继承；所有方法只通过 self._conn() 拿连接。
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any, Dict, List, Optional

try:
    from .textutil import (quantize, q8_cos, unit, fts_expr, coverage, mask_private, safe_text,
                           parse_when)
except ImportError:  # pragma: no cover
    from textutil import (quantize, q8_cos, unit, fts_expr, coverage, mask_private, safe_text,  # type: ignore
                          parse_when)


SEG_DDL = """
CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL DEFAULT '',
    session TEXT NOT NULL DEFAULT '',
    start_at REAL NOT NULL,
    end_at REAL NOT NULL,
    n INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    closed INTEGER NOT NULL DEFAULT 0,
    dims INTEGER NOT NULL DEFAULT 0,
    scale REAL,
    q8 BLOB,
    emb_model TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_seg_owner ON segments(owner, end_at DESC);
"""

SEG_FTS_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS segments_fts USING fts5(
    body, content='', tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS seg_fts_ad AFTER DELETE ON segments BEGIN
    INSERT INTO segments_fts(segments_fts, rowid, body) VALUES ('delete', old.id, old.summary || ' ' || old.text);
END;
"""

SEG_MAX_LINES = 60
SEG_MAX_CHARS = 6000


class SegMixin:
    seg_fts = False

    def _init_seg(self) -> None:
        c = self._conn()
        try:
            c.executescript(SEG_DDL)
            c.commit()
            try:
                c.executescript(SEG_FTS_DDL)
                c.execute("SELECT rowid FROM segments_fts WHERE segments_fts MATCH '\"abc\"' LIMIT 0").fetchall()   # v5.17.2.5 老 SQLite：真查一次
                c.commit()
                self.seg_fts = True
            except sqlite3.DatabaseError:
                self.seg_fts = False
                try:
                    c.rollback()
                    c.execute("DROP TRIGGER IF EXISTS seg_fts_ad")
                    c.commit()
                except sqlite3.DatabaseError:
                    pass
        finally:
            c.close()

    # ── 全文索引：contentless 表，段的字变了就先删后加（删的时候要给旧内容）
    def _seg_fts_put(self, c, sid: int, old: Optional[str], new: str) -> None:
        if not self.seg_fts:
            return
        try:
            if old is not None:
                c.execute("INSERT INTO segments_fts(segments_fts, rowid, body) VALUES ('delete', ?, ?)", (sid, old))
            c.execute("INSERT INTO segments_fts(rowid, body) VALUES (?, ?)", (sid, new))
        except sqlite3.DatabaseError:
            pass

    # ─────────────────────────────── 写
    def seg_append(self, owner: str, who: str, text: str, ts: Optional[float] = None, session: str = "",
                   gap_sec: float = 1800.0) -> int:
        """记一句原话。返回它落在哪一段（0 = 没记）。隐私：手机号、身份证这类先打码。"""
        t = safe_text(mask_private((text or "").strip().replace("\n", " ")))[:400]
        if not owner or not t or owner.startswith("guest:"):
            return 0
        ts = float(ts if ts is not None else time.time())
        line = f"{who}：{t}"
        c = self._conn()
        try:
            r = c.execute("SELECT id, end_at, n, text, summary FROM segments WHERE owner=? AND closed=0"
                          " ORDER BY end_at DESC LIMIT 1", (owner,)).fetchone()
            if r and (ts - float(r["end_at"]) > gap_sec or int(r["n"]) >= SEG_MAX_LINES
                      or len(r["text"]) + len(line) > SEG_MAX_CHARS):
                c.execute("UPDATE segments SET closed=1 WHERE id=?", (r["id"],))
                r = None
            if r:
                new = r["text"] + "\n" + line
                c.execute("UPDATE segments SET text=?, n=n+1, end_at=? WHERE id=?", (new, ts, r["id"]))
                self._seg_fts_put(c, int(r["id"]), r["summary"] + " " + r["text"], r["summary"] + " " + new)
                sid = int(r["id"])
            else:
                cur = c.execute("INSERT INTO segments (owner, session, start_at, end_at, n, text) VALUES (?,?,?,?,1,?)",
                                (owner, session or "", ts, ts, line))
                sid = int(cur.lastrowid)
                self._seg_fts_put(c, sid, None, " " + line)
            c.commit()
            return sid
        finally:
            c.close()

    def seg_close_idle(self, gap_sec: float = 1800.0, now: Optional[float] = None) -> int:
        now = float(now if now is not None else time.time())
        c = self._conn()
        try:
            cur = c.execute("UPDATE segments SET closed=1 WHERE closed=0 AND end_at<?", (now - gap_sec,))
            c.commit()
            return cur.rowcount
        finally:
            c.close()

    def seg_latest(self, owner: str, within_sec: float = 6 * 3600) -> Optional[Dict[str, Any]]:
        c = self._conn()
        try:
            r = c.execute("SELECT id, start_at, end_at, n, summary FROM segments WHERE owner=? AND end_at>?"
                          " ORDER BY end_at DESC LIMIT 1", (owner, time.time() - within_sec)).fetchone()
            return dict(r) if r else None
        finally:
            c.close()

    def seg_for_text(self, owner: str, text: str, within_sec: float = 3 * 86400) -> Optional[Dict[str, Any]]:
        """最近几天里含这句原话的那一段。"""
        key = safe_text(mask_private((text or "").strip().replace("\n", " ")))[:30]
        if not key:
            return None
        c = self._conn()
        try:
            r = c.execute("SELECT id, start_at, end_at, n, summary FROM segments WHERE owner=? AND end_at>? AND instr(text, ?)>0"
                          " ORDER BY end_at DESC LIMIT 1", (owner, time.time() - within_sec, key)).fetchone()
            return dict(r) if r else None
        finally:
            c.close()

    def seg_set_summary(self, sid: int, owner: str, summary: str) -> bool:
        s = safe_text(mask_private((summary or "").strip()))[:80]
        if not s:
            return False
        c = self._conn()
        try:
            r = c.execute("SELECT text, summary FROM segments WHERE id=? AND owner=?", (int(sid), owner)).fetchone()
            if not r:
                return False
            old = r["summary"]
            # 一段整理了好几次：摘要接着往后写（最多 3 句），不覆盖前面的
            parts = [x for x in old.split("；") if x] if old else []
            if s not in parts:
                parts = (parts + [s])[-3:]
            new = "；".join(parts)
            c.execute("UPDATE segments SET summary=?, dims=0, q8=NULL WHERE id=?", (new, int(sid)))
            self._seg_fts_put(c, int(sid), old + " " + r["text"], new + " " + r["text"])
            c.commit()
            return True
        finally:
            c.close()

    def seg_need_vec(self, limit: int = 20, model: str = "") -> List[Dict[str, Any]]:
        """关上了、还没向量（或者向量是别的模型算的）的段。"""
        c = self._conn()
        try:
            rows = c.execute("SELECT id, owner, text, summary FROM segments WHERE closed=1 AND (q8 IS NULL OR emb_model<>?)"
                             " AND emb_model<>?"         # v5.17.2.4 这个模型算不出来的（全零向量）标过了，别每次卡在它上面
                             " ORDER BY end_at DESC LIMIT ?", (model or "", "!" + (model or ""), int(limit))).fetchall()
            return [dict(r) for r in rows]
        finally:
            c.close()

    def seg_set_vec(self, sid: int, vec, model: str = "") -> bool:
        qv = quantize(vec) if vec is not None else None
        if not qv:
            if vec is not None:              # 算回来了但是零向量：标一下，以后不再送
                c = self._conn()
                try:
                    c.execute("UPDATE segments SET emb_model=? WHERE id=?", ("!" + (model or ""), int(sid)))
                    c.commit()
                finally:
                    c.close()
            return False
        c = self._conn()
        try:
            c.execute("UPDATE segments SET dims=?, scale=?, q8=?, emb_model=? WHERE id=?",
                      (len(vec), qv[0], qv[1], model or "", int(sid)))
            c.commit()
            return True
        finally:
            c.close()

    @staticmethod
    def seg_embed_text(row: Dict[str, Any]) -> str:
        """算向量用的字：有摘要用摘要 + 他说的话开头，没有就用这段最后 500 字。"""
        his = [ln.split("：", 1)[1] for ln in (row.get("text") or "").split("\n") if "：" in ln and not ln.startswith("我：")]
        body = "；".join(his)[-500:] or (row.get("text") or "")[-500:]
        return ((row.get("summary") or "") + "\n" + body).strip()[:600]

    # ─────────────────────────────── 读
    def seg_get(self, sid: int, owner: str = "") -> Optional[Dict[str, Any]]:
        c = self._conn()
        try:
            r = c.execute("SELECT id, owner, session, start_at, end_at, n, text, summary, closed FROM segments"
                          " WHERE id=?" + (" AND owner=?" if owner else ""),
                          (int(sid), owner) if owner else (int(sid),)).fetchone()
            return dict(r) if r else None
        finally:
            c.close()

    def seg_search(self, query: str, owner: str, query_vec=None, limit: int = 3, model: str = "",
                   since: Optional[float] = None, until: Optional[float] = None) -> List[Dict[str, Any]]:
        """按字面和按意思找原话段。返回 [{id, start_at, end_at, summary, text, _score, _cos, _cover}]。"""
        q = (query or "").strip()
        if not owner or not q:
            return []
        win = None
        if since is None and until is None:
            try:
                win = parse_when(q)
            except Exception:
                win = None
        lo, hi = (since, until) if (since is not None or until is not None) else (win or (None, None))
        c = self._conn()
        try:
            cond, args = "owner=?", [owner]
            if lo is not None:
                cond += " AND end_at>=?"
                args.append(float(lo))
            if hi is not None:
                cond += " AND start_at<=?"
                args.append(float(hi))
            ranks: Dict[int, float] = {}
            # 全文
            if self.seg_fts:
                expr = fts_expr([q])
                if expr:
                    try:
                        # v5.17.2.4 只在这个人（和时间窗）里排：以前取全库前 40 再筛，人一多自己的段全被挤掉
                        cj = cond.replace("owner=?", "s.owner=?").replace("end_at", "s.end_at").replace("start_at", "s.start_at")
                        ids = [r[0] for r in c.execute(
                            "SELECT f.rowid FROM segments_fts f JOIN segments s ON s.id=f.rowid"
                            f" WHERE segments_fts MATCH ? AND {cj} ORDER BY f.rank LIMIT 40", (expr, *args))]
                        for i, sid in enumerate(ids):
                            ranks[sid] = ranks.get(sid, 0.0) + 1.0 / (60 + i + 1)
                    except sqlite3.DatabaseError:
                        pass
            # 短词（不到 3 个字 trigram 找不到）、说法对不上整串（「领导骂我」↔「被领导骂了」）：
            # 最近 400 段按字面覆盖度兜一下（跟记忆检索的二元组那路一个意思）
            if len(ranks) < limit:
                cand = []
                for r in c.execute(f"SELECT id, summary, text FROM segments WHERE {cond} ORDER BY end_at DESC LIMIT 400",
                                   args):
                    cv = max(coverage(q, r["summary"] or ""), coverage(q, r["text"] or ""))
                    if cv >= 0.5:
                        cand.append((cv, r["id"]))
                for i, (cv, sid) in enumerate(sorted(cand, reverse=True)[:40]):
                    ranks[sid] = ranks.get(sid, 0.0) + 1.0 / (60 + i + 1)
            # 向量
            cos_of: Dict[int, float] = {}
            u = unit(query_vec) if query_vec is not None else None
            if u is not None:
                rows = c.execute(f"SELECT id, scale, q8 FROM segments WHERE {cond} AND q8 IS NOT NULL AND dims=?"
                                 + (" AND emb_model=?" if model else "") + " ORDER BY end_at DESC LIMIT 5000",
                                 (*args, len(u), *([model] if model else []))).fetchall()
                sc = sorted(((q8_cos(u, r["scale"], r["q8"]), r["id"]) for r in rows), reverse=True)[:40]
                for i, (cs_, sid) in enumerate(sc):
                    if cs_ < 0.35:
                        break
                    cos_of[sid] = cs_
                    ranks[sid] = ranks.get(sid, 0.0) + 1.0 / (60 + i + 1)
            if not ranks:
                return []
            top = sorted(ranks.items(), key=lambda x: -x[1])[:max(limit * 4, 12)]
            out = []
            for sid, rr in top:
                r = c.execute(f"SELECT id, start_at, end_at, n, text, summary FROM segments WHERE id=? AND {cond}",
                              (sid, *args)).fetchone()
                if not r:
                    continue
                d = dict(r)
                cov = max(coverage(q, d["summary"]), coverage(q, d["text"]))
                d["_cos"] = round(cos_of.get(sid, 0.0), 3)
                d["_cover"] = round(cov, 3)
                d["_score"] = rr
                # 门槛：字面要接住一半，或者意思很近
                if cov >= 0.5 or d["_cos"] >= 0.55:
                    out.append(d)
            out.sort(key=lambda d: -(d["_score"] + 0.02 * d["_cover"] + 0.02 * d["_cos"]))
            return out[:limit]
        finally:
            c.close()

    @staticmethod
    def seg_excerpt(seg: Dict[str, Any], query: str = "", max_chars: int = 120) -> str:
        """从一段原话里挑跟这句最沾边的那一两行。"""
        lines = [ln for ln in (seg.get("text") or "").split("\n") if ln.strip()]
        if not lines:
            return ""
        if not query:
            return "\n".join(lines[:2])[:max_chars]
        best = max(range(len(lines)), key=lambda i: coverage(query, lines[i]))
        pick = lines[max(0, best - 1): best + 1] if best else lines[:2]
        return "\n".join(pick)[:max_chars]

    def seg_link(self, mid: int, owner: str, quote: str, within_sec: float = 3 * 86400) -> int:
        """这条记忆出自哪一段：最近几天的段里找含这句原话的那段，挂上。返回段号（0 = 没找到）。"""
        qt = (quote or "").strip()
        if not qt or not mid:
            return 0
        key = safe_text(mask_private(qt.replace("\n", " ")))[:60]
        c = self._conn()
        try:
            r = c.execute("SELECT id FROM segments WHERE owner=? AND end_at>? AND instr(text, ?)>0"
                          " ORDER BY end_at DESC LIMIT 1", (owner, time.time() - within_sec, key[:30])).fetchone()
            if not r:
                return 0
            c.execute("UPDATE memories SET seg_id=? WHERE id=? AND owner=?", (int(r[0]), int(mid), owner))
            c.commit()
            return int(r[0])
        finally:
            c.close()

    def count_frozen(self, owner: str, below: float) -> int:
        """淡到冻结线以下、平时不自动想起的（在用、没失效、没隐藏；底线 / 忌讳这些本来就到不了）。"""
        c = self._conn()
        try:
            return int(c.execute("SELECT COUNT(*) FROM memories WHERE owner=? AND status='active' AND invalid_at IS NULL"
                                 " AND hidden=0 AND pinned=0 AND importance<?", (owner, float(below))).fetchone()[0])
        finally:
            c.close()

    def seg_attach(self, mid: int, owner: str, sid: int) -> bool:
        """直接把记忆挂到某一段上（还没挂过的才挂）。"""
        c = self._conn()
        try:
            cur = c.execute("UPDATE memories SET seg_id=? WHERE id=? AND owner=? AND seg_id IS NULL"
                            " AND EXISTS (SELECT 1 FROM segments WHERE id=? AND owner=?)",
                            (int(sid), int(mid), owner, int(sid), owner))
            c.commit()
            return cur.rowcount > 0
        finally:
            c.close()

    def seg_stats(self, owner: str) -> Dict[str, Any]:
        c = self._conn()
        try:
            r = c.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(text)),0), SUM(q8 IS NOT NULL), SUM(summary<>''),"
                          " MIN(start_at) FROM segments WHERE owner=?", (owner,)).fetchone()
            linked = c.execute("SELECT COUNT(*) FROM memories WHERE owner=? AND seg_id IS NOT NULL", (owner,)).fetchone()[0]
            return {"n": int(r[0] or 0), "chars": int(r[1] or 0), "vec": int(r[2] or 0), "sum": int(r[3] or 0),
                    "since": float(r[4]) if r[4] else 0.0, "linked": int(linked or 0)}
        finally:
            c.close()

    def seg_purge(self, keep_days: float, now: Optional[float] = None) -> int:
        """archive_keep_days 天前结束的段删掉（0 = 不删）。记忆上的 seg_id 跟着清掉。"""
        if not keep_days or keep_days <= 0:
            return 0
        now = float(now if now is not None else time.time())
        cut = now - float(keep_days) * 86400
        c = self._conn()
        try:
            ids = [r[0] for r in c.execute("SELECT id FROM segments WHERE closed=1 AND end_at<?", (cut,))]
            if not ids:
                return 0
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                ph = ",".join("?" * len(part))
                c.execute(f"UPDATE memories SET seg_id=NULL WHERE seg_id IN ({ph})", part)
                c.execute(f"DELETE FROM segments WHERE id IN ({ph})", part)
            c.commit()
            return len(ids)
        finally:
            c.close()
