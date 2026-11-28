"""记忆库核心：建表、迁移、写入、混合检索、衰减、向量索引（int8 + 聚类）。MemoryStore 在这里。

v5.5 由这些文件合成（按顺序）：store_vec.py、store.py
"""

from __future__ import annotations

import array
import json
import math
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from .store_extra import (CareMixin, GraphMixin, AdminMixin)
    from .store_seg import SegMixin
    from .textutil import (dequant, dot, kmeans, nearest, q8_cos, quantize, top_clusters, unit,
                           unpack_vec, BASE_RATE, MAX_DAILY_DROP, FLOOR, PROTECTED, FRESH_HOURS,
                           REINFORCE, REINFORCE_CAP, PHASES, EMOTIONS, phase_of, freshness,
                           salience, review_factor, emotion_factor, decay_rate, pack_vec, _SUMPROD,
                           _dot, cosine, text_similarity, normalize, parse_query, fts_expr, _edit1,
                           fuzzy_similarity, NEGATION_RE, negation_core, _PRIV_RE, mask_private,
                           safe_text, looks_like_instruction, is_night, health_score, _WEEKDAY,
                           _DAY, _today0, parse_when, parse_due, _segments, anchor_df,
                           bigram_jaccard, coverage, lex_rel, mmr, near_duplicate, needs_context,
                           parse_when_ext, query_grams, NON_ANCHOR, STOP_CHARS, _anchor_ok,
                           norm_text, syn_probes, rel_hints)
except ImportError:  # pragma: no cover
    from store_extra import (CareMixin, GraphMixin, AdminMixin)  # type: ignore
    from store_seg import SegMixin  # type: ignore
    from textutil import (dequant, dot, kmeans, nearest, q8_cos, quantize, top_clusters, unit,
                          unpack_vec, BASE_RATE, MAX_DAILY_DROP, FLOOR, PROTECTED, FRESH_HOURS,
                          REINFORCE, REINFORCE_CAP, PHASES, EMOTIONS, phase_of, freshness,
                          salience, review_factor, emotion_factor, decay_rate, pack_vec, _SUMPROD,
                          _dot, cosine, text_similarity, normalize, parse_query, fts_expr, _edit1,
                          fuzzy_similarity, NEGATION_RE, negation_core, _PRIV_RE, mask_private,
                          safe_text, looks_like_instruction, is_night, health_score, _WEEKDAY,
                          _DAY, _today0, parse_when, parse_due, _segments, anchor_df,
                          bigram_jaccard, coverage, lex_rel, mmr, near_duplicate, needs_context,
                          parse_when_ext, query_grams, NON_ANCHOR, STOP_CHARS, _anchor_ok,
                          norm_text, syn_probes, rel_hints)  # type: ignore


# ══════════════════════════════════════════════════════════════ v5.1 记忆存储 · 向量索引（纯标准库，替代以前「只扫最新 3000 条」）。（v5.4 及以前是 store_vec.py）
#
# - vec_index：每条有向量的记忆一份 int8 副本（读的数据量是 float32 的 1/4）+ 所属聚类
# - vec_centroids：按维度存一组聚类中心（球面 k-means，后台建）
# - 原始向量（memories.embedding）不动：模型换了、索引坏了，都能从它重建
# - 触发器：记忆的向量改了 → 索引那份删掉、记进 vec_dirty；记忆删了 → 索引那份删掉
# - 没进索引的（id 比「已索引到」大的新记忆 + vec_dirty 里的）检索时直接精确扫，不用等后台
#
# 检索：库小（≤ VEC_BRUTE 条）全量扫 int8；库大且聚类建好了，只扫离查询最近的几簇。
# 由 store.MemoryStore 继承；所有方法只通过 self._conn() 拿连接。

VEC_DDL = """
CREATE TABLE IF NOT EXISTS vec_index (
    memory_id INTEGER PRIMARY KEY,
    owner TEXT NOT NULL DEFAULT '',
    dims INTEGER NOT NULL,
    cluster INTEGER NOT NULL DEFAULT -1,
    scale REAL NOT NULL,
    q8 BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vec_cl ON vec_index(owner, dims, cluster);
CREATE TABLE IF NOT EXISTS vec_centroids (
    dims INTEGER NOT NULL,
    cid INTEGER NOT NULL,
    vec BLOB NOT NULL,
    PRIMARY KEY (dims, cid)
);
CREATE TABLE IF NOT EXISTS vec_dirty (
    memory_id INTEGER PRIMARY KEY
);
DROP TRIGGER IF EXISTS vec_ix_au;
CREATE TRIGGER vec_ix_au AFTER UPDATE OF embedding ON memories BEGIN
    DELETE FROM vec_index WHERE memory_id=old.id;
    INSERT OR IGNORE INTO vec_dirty (memory_id) VALUES (old.id);
END;
CREATE TRIGGER IF NOT EXISTS vec_ix_ad AFTER DELETE ON memories BEGIN
    DELETE FROM vec_index WHERE memory_id=old.id;
END;
"""

VEC_BRUTE = 4000        # 一个人的向量不超过这么多就全量扫 int8（512 维约 60 毫秒）
VEC_IVF_MIN = 4000      # 全库向量到这么多才值得建聚类
VEC_UNINDEXED = 400     # 还没进索引的新记忆，检索时最多精确扫这么多
VEC_PROBE_MIN = 6       # 至少探这么多簇
VEC_PROBE_FRAC = 0.125  # 一般探离查询最近的 1/8 簇


class VecMixin:
    _cents_cache: Dict[int, Tuple[float, List[array.array]]]

    def _init_vec(self) -> None:
        self._cents_cache = {}
        c = self._conn()
        try:
            c.executescript(VEC_DDL)
            cols = {r[1] for r in c.execute("PRAGMA table_info(vec_index)")}
            if "model" not in cols:      # v5.3：记下是哪个模型的向量，换了模型不混着比
                c.execute("ALTER TABLE vec_index ADD COLUMN model TEXT NOT NULL DEFAULT ''")
                c.execute("UPDATE vec_index SET model=COALESCE((SELECT embedding_model FROM memories m"
                          " WHERE m.id=vec_index.memory_id), '')")
            c.commit()
        finally:
            c.close()

    # ── 聚类中心（带缓存：建一次，几天才变）
    def _centroids(self, dims: int) -> List[array.array]:
        cache = getattr(self, "_cents_cache", None)
        if cache is None:
            self._cents_cache = cache = {}
        ver = self.state_get(f"vec_built:{dims}", "")
        hit = cache.get(dims)
        if hit and hit[0] == ver:
            return hit[1]
        c = self._conn()
        try:
            rows = c.execute("SELECT vec FROM vec_centroids WHERE dims=? ORDER BY cid", (dims,)).fetchall()
        finally:
            c.close()
        cents = [array.array("f", bytes(r[0])) for r in rows]
        cache[dims] = (ver, cents)
        return cents

    # ── 检索用：返回 [(cos, memory_id)]，已按 cos 降序
    def vec_candidates(self, c, qv, where: str, wargs: List[Any], owner: str,
                       limit: int = 60, min_cos: float = 0.3) -> List[Tuple[float, int]]:
        uq = unit(qv)
        if uq is None:
            return []
        dims = len(uq)
        out: Dict[int, float] = {}
        # ① 还没进索引的（新写的、刚改的）：精确算
        hw = self._vec_hw(c)
        model = getattr(self, "emb_model", "") or ""
        mf, ma = ("", []) if not model else (" AND (m.embedding_model=? OR COALESCE(m.embedding_model, '')='')", [model])
        for r in c.execute("SELECT m.id, m.embedding FROM memories m WHERE " + where + mf +
                           " AND m.embedding IS NOT NULL AND (m.id>? OR m.id IN (SELECT memory_id FROM vec_dirty))"
                           " ORDER BY m.id DESC LIMIT ?", list(wargs) + ma + [hw, VEC_UNINDEXED]):
            mv = unpack_vec(r[1])
            if mv is None or len(mv) != dims:
                continue
            um = unit(mv)
            if um is not None:
                out[r[0]] = dot(uq, um)
        # ② 索引里的
        n = c.execute("SELECT COUNT(*) FROM vec_index WHERE owner=? AND dims=?", (owner, dims)).fetchone()[0]
        clusters: Optional[List[int]] = None
        if n > VEC_BRUTE:
            cents = self._centroids(dims)
            if cents:
                probe = max(VEC_PROBE_MIN, int(math.ceil(len(cents) * VEC_PROBE_FRAC)))
                clusters = top_clusters(uq, cents, probe) + [-1]
        # 只扫索引表本身（不 JOIN），先按余弦挑出一批，再一次性核对这批是否还有效、是不是这个人的
        sql = "SELECT memory_id, scale, q8 FROM vec_index WHERE owner=? AND dims=?"
        args: List[Any] = [owner, dims]
        if model:
            sql += " AND (model=? OR model='')"
            args.append(model)
        if clusters is not None:
            sql += " AND cluster IN (%s)" % ",".join("?" * len(clusters))
            args += clusters
        elif n > VEC_BRUTE:
            sql += " ORDER BY memory_id DESC LIMIT %d" % VEC_BRUTE   # 聚类还没建：先看最新的
        pool = []
        for mid, sc, blob in c.execute(sql, args):
            if mid not in out:
                cs = q8_cos(uq, sc, blob)
                if cs >= min_cos:
                    pool.append((cs, mid))
        pool.sort(reverse=True)
        pool = pool[:max(limit * 4, 80)]
        if pool:
            ok = {r[0] for r in c.execute("SELECT m.id FROM memories m WHERE m.id IN (%s) AND %s"
                                          % (",".join("?" * len(pool)), where),
                                          [mid for _, mid in pool] + list(wargs))}
            for cs, mid in pool:
                if mid in ok:
                    out[mid] = cs
        res = sorted(((cs, mid) for mid, cs in out.items() if cs >= min_cos), reverse=True)
        return res[:limit]

    def _vec_hw(self, c) -> int:
        r = c.execute("SELECT value FROM state WHERE key='vec_hw'").fetchone()
        try:
            return int(r[0]) if r and r[0] else 0
        except (TypeError, ValueError):
            return 0

    # ── 后台维护：补索引、清残留、需要时重建聚类
    def vec_maintain(self, budget: int = 3000, now: Optional[float] = None,
                     force_rebuild: bool = False) -> Dict[str, Any]:
        now = now if now is not None else time.time()
        st = {"indexed": 0, "removed": 0, "rebuilt": []}
        c = self._conn()
        try:
            cur = c.execute("DELETE FROM vec_index WHERE memory_id NOT IN"
                            " (SELECT id FROM memories WHERE embedding IS NOT NULL)")
            st["removed"] = cur.rowcount or 0
            c.execute("UPDATE vec_index SET owner=(SELECT owner FROM memories m WHERE m.id=vec_index.memory_id)"
                      " WHERE owner<>(SELECT owner FROM memories m WHERE m.id=vec_index.memory_id)")
            hw = self._vec_hw(c)
            c.execute("DELETE FROM vec_dirty WHERE memory_id NOT IN (SELECT id FROM memories WHERE embedding IS NOT NULL)")
            # v5.17.2.4 先提交：下面的 _centroids 会用同一条连接读 state，它 close 时会把没提交的这几步回滚掉
            c.commit()
            top0 = c.execute("SELECT MAX(id) FROM memories").fetchone()[0] or 0   # 先取：免得扫描期间新插进来的被跳过
            rows = c.execute("SELECT m.id, m.owner, m.embedding, COALESCE(m.embedding_model, '') FROM memories m"
                             " WHERE m.embedding IS NOT NULL"
                             " AND (m.id>? OR m.id IN (SELECT memory_id FROM vec_dirty)) ORDER BY m.id LIMIT ?",
                             (hw, budget)).fetchall()
            batch = []
            for mid, owner, blob, emodel in rows:
                mv = unpack_vec(blob)
                qz = quantize(mv) if mv is not None else None
                if qz is None:
                    continue
                dims = len(mv)
                cents = self._centroids(dims)
                cl = nearest(unit(mv), cents) if cents else -1
                batch.append((mid, owner, dims, cl, qz[0], qz[1], emodel))
            if batch:
                c.executemany("INSERT OR REPLACE INTO vec_index (memory_id, owner, dims, cluster, scale, q8, model)"
                              " VALUES (?,?,?,?,?,?,?)", batch)
            if rows:
                c.executemany("DELETE FROM vec_dirty WHERE memory_id=?", [(r[0],) for r in rows])
            if len(rows) < budget:
                new_hw = max(hw, int(top0))
            else:
                new_hw = max([hw] + [int(r[0]) for r in rows if int(r[0]) > hw])
            c.execute("INSERT OR REPLACE INTO state(key, value) VALUES ('vec_hw', ?)", (str(new_hw),))
            st["indexed"] = len(batch)
            c.commit()
            dims_rows = c.execute("SELECT dims, COUNT(*), SUM(cluster=-1) FROM vec_index GROUP BY dims").fetchall()
        finally:
            c.close()
        for dims, n, loose in dims_rows:
            if n < VEC_IVF_MIN and not force_rebuild:
                continue
            built_n = float(self.state_get(f"vec_built_n:{dims}", "0") or 0)
            built_ts = float(self.state_get(f"vec_built_ts:{dims}", "0") or 0)
            if (force_rebuild or not built_n or n > built_n * 1.5 or (loose or 0) > n * 0.2
                    or now - built_ts > 7 * 86400):
                self.vec_rebuild(int(dims), now=now)
                st["rebuilt"].append(int(dims))
        return st

    def vec_rebuild(self, dims: int, sample: int = 2500, now: Optional[float] = None) -> int:
        """重建这个维度的聚类中心，并把所有向量重新归簇。返回簇数。"""
        now = now if now is not None else time.time()
        c = self._conn()
        try:
            n = c.execute("SELECT COUNT(*) FROM vec_index WHERE dims=?", (dims,)).fetchone()[0]
            if n == 0:
                return 0
            step = max(1, n // sample)
            rows = c.execute("SELECT scale, q8 FROM vec_index WHERE dims=? AND (memory_id % ?)=0 LIMIT ?",
                             (dims, step, sample)).fetchall()
            if len(rows) < 16:
                rows = c.execute("SELECT scale, q8 FROM vec_index WHERE dims=? LIMIT ?", (dims, sample)).fetchall()
        finally:
            c.close()
        vecs = [unit(dequant(sc, bytes(b))) for sc, b in rows]
        vecs = [v for v in vecs if v is not None]
        k = max(8, min(64, int(math.sqrt(n) / 2)))
        cents = kmeans(vecs, k)
        c = self._conn()
        try:
            c.execute("DELETE FROM vec_centroids WHERE dims=?", (dims,))
            c.executemany("INSERT INTO vec_centroids (dims, cid, vec) VALUES (?,?,?)",
                          [(dims, i, v.tobytes()) for i, v in enumerate(cents)])
            ups = []
            for mid, sc, b in c.execute("SELECT memory_id, scale, q8 FROM vec_index WHERE dims=?", (dims,)).fetchall():
                q = array.array("b")
                q.frombytes(bytes(b))
                ups.append((nearest(q, cents), mid))     # 归簇只看方向，int8 不用还原
            c.executemany("UPDATE vec_index SET cluster=? WHERE memory_id=?", ups)
            c.commit()
        finally:
            c.close()
        self.state_set(f"vec_built_n:{dims}", str(n))
        self.state_set(f"vec_built_ts:{dims}", str(now))
        self.state_set(f"vec_built:{dims}", f"{now:.3f}")
        return len(cents)

    def stale_vectors(self, owner: str = "", model: str = "") -> int:
        """这个人有几条向量是别的模型算的（换了向量模型以后，它们不再参与按意思找）。"""
        if not model:
            return 0
        c = self._conn()
        try:
            return int(c.execute("SELECT COUNT(*) FROM memories WHERE owner=? AND status='active'"
                                 " AND embedding IS NOT NULL AND COALESCE(embedding_model, '')<>''"
                                 " AND embedding_model<>?", (owner, model)).fetchone()[0])
        finally:
            c.close()

    def vec_stats(self) -> Dict[str, Any]:
        c = self._conn()
        try:
            rows = c.execute("SELECT dims, COUNT(*), SUM(cluster=-1) FROM vec_index GROUP BY dims").fetchall()
            pending = c.execute("SELECT COUNT(*) FROM memories m WHERE m.embedding IS NOT NULL AND"
                                " (m.id>? OR m.id IN (SELECT memory_id FROM vec_dirty))", (self._vec_hw(c),)).fetchone()[0]
            cl = dict(c.execute("SELECT dims, COUNT(*) FROM vec_centroids GROUP BY dims").fetchall())
        finally:
            c.close()
        return {"dims": [{"dims": d, "n": n, "loose": int(lo or 0), "clusters": int(cl.get(d, 0))}
                         for d, n, lo in rows], "pending": int(pending)}


# ══════════════════════════════════════════════════════════════ 记忆核心 · 存储层（门面）。（v5.4 及以前是 store.py）
#
# v4.3 拆分：
# - textutil.py   纯函数（遗忘曲线、相似度、向量、时间解析、脱敏）
# - store.py      建表、迁移、连接、写入、混合检索、衰减、基础增删改查（本文件）
# - store_extra.py 心情流水、约定、称呼、顺带想起、实体关系、整理落库、反思、管理、体检、备份、导入导出、报表
#
# 连接：每个线程复用一条 SQLite 连接（以前每个方法 connect/close 一次，一轮注入十几次）。
# 外部照旧从 store 导入所有名字。

DDL = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'episodic',
    topic TEXT,
    importance REAL NOT NULL DEFAULT 0.5,
    created_at REAL NOT NULL,
    last_access_at REAL,
    access_count INTEGER NOT NULL DEFAULT 0,
    sentiment TEXT,
    valence REAL,
    arousal REAL,
    embedding BLOB,
    embedding_model TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    source TEXT
);
CREATE INDEX IF NOT EXISTS idx_owner ON memories(owner, status);
CREATE INDEX IF NOT EXISTS idx_imp ON memories(importance DESC);
CREATE INDEX IF NOT EXISTS idx_time ON memories(created_at DESC);

CREATE TABLE IF NOT EXISTS emotions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL,
    emotion TEXT NOT NULL,
    valence REAL NOT NULL,
    arousal REAL NOT NULL,
    intensity REAL NOT NULL DEFAULT 0.6,
    memory_id INTEGER,
    trigger TEXT
);
CREATE INDEX IF NOT EXISTS idx_emo_ts ON emotions(owner, ts DESC);
CREATE INDEX IF NOT EXISTS idx_emo_mem ON emotions(memory_id);

CREATE TABLE IF NOT EXISTS state (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id INTEGER NOT NULL,
    old_text TEXT NOT NULL,
    new_text TEXT NOT NULL,
    ts REAL NOT NULL,
    source TEXT
);
CREATE INDEX IF NOT EXISTS idx_rev_mem ON revisions(memory_id, ts DESC);

CREATE TABLE IF NOT EXISTS promises (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    created_at REAL NOT NULL,
    due_at REAL,
    status TEXT NOT NULL DEFAULT 'open',
    done_at REAL
);
CREATE INDEX IF NOT EXISTS idx_prom ON promises(owner, status, due_at);

CREATE TABLE IF NOT EXISTS synonyms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL DEFAULT '',
    grp TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL DEFAULT '',
    canonical TEXT NOT NULL,
    alias TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alias ON aliases(owner, alias);
"""

# v3.3 新列：旧库通过 _migrate 无损补齐
V4_DDL = """
CREATE TABLE IF NOT EXISTS entities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    etype TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    UNIQUE(owner, name)
);
CREATE TABLE IF NOT EXISTS memory_entities (
    memory_id INTEGER NOT NULL,
    entity_id INTEGER NOT NULL,
    PRIMARY KEY (memory_id, entity_id)
);
CREATE INDEX IF NOT EXISTS idx_me_ent ON memory_entities(entity_id);
CREATE TABLE IF NOT EXISTS relations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL DEFAULT '',
    src TEXT NOT NULL,
    rel TEXT NOT NULL,
    dst TEXT NOT NULL,
    memory_id INTEGER,
    valid_at REAL NOT NULL,
    invalid_at REAL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rel_src ON relations(owner, src);
CREATE INDEX IF NOT EXISTS idx_rel_dst ON relations(owner, dst);
CREATE INDEX IF NOT EXISTS idx_rel_mem ON relations(memory_id);
-- v5.15.1.3 补图谱看过哪些记忆（里面本来就没有关系的不再反复送去模型；LightRAG 的 doc_status 同一个道理）
CREATE TABLE IF NOT EXISTS graph_scan (
    memory_id INTEGER PRIMARY KEY,
    owner TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS search_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL DEFAULT '',
    q TEXT NOT NULL,
    hits INTEGER NOT NULL DEFAULT 0,
    ts REAL NOT NULL
);
"""

FTS_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    text, content='memories', content_rowid='id', tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS mem_fts_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS mem_fts_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS mem_fts_au AFTER UPDATE OF text ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text);
END;
"""

RRF_K = 60
_TITLE_RE = re.compile(r"《([^《》\n]{1,20})》")
# v5.1：可信度参与排序。推测、转述来的排在亲口说的后面
_CONF_FACTOR = {"推测": 0.88, "转述": 0.93, "归纳": 0.97}
# 同一类才可能是同一件事（偏好和忌讳再像也不合并）
_DEDUP_KIND = {"episodic": "ev", "semantic": "ev"}

_MEM_NEW_COLS = {
    "valid_at": "REAL",
    "invalid_at": "REAL",
    "superseded_by": "INTEGER",
    "tags": "TEXT NOT NULL DEFAULT ''",
    "pinned": "INTEGER NOT NULL DEFAULT 0",
    "favorite": "INTEGER NOT NULL DEFAULT 0",
    # v3.4
    "hidden": "INTEGER NOT NULL DEFAULT 0",
    "confidence": "TEXT",
    # v4.0
    "weight": "REAL",            # 固有重要度：不衰减，只由人/模型显式设定
    "locked": "INTEGER NOT NULL DEFAULT 0",
    "expires_at": "REAL",
    "evidence": "TEXT",          # 反思条目引用的原始记忆 id（逗号分隔）
    # v5.1
    "quote": "TEXT",             # 自动整理时，这条记忆来自对方的哪句原话
    "rolled_into": "INTEGER",    # 被归纳进了哪条习惯（原文保留）
    # v5.9.1
    "hooks": "TEXT NOT NULL DEFAULT ''",   # 他以后可能换的说法（整理时模型顺手写 / 手动「也叫」），逗号分隔
    # v5.17.2
    "seg_id": "INTEGER",          # 出自哪一段原话（segments.id）；原话段删了就清成 NULL
    # v5.17.2.4
    "deleted_at": "REAL",         # 什么时候进的回收站（触发器写），瘦身按它算 30 天
}


class _ReusedConn(sqlite3.Connection):
    """同一线程复用的连接。调用方照旧在 finally 里 close()：
    这里只回滚没提交的事务，不真关；store.close() 时才真关。"""

    def close(self):  # noqa: D401
        try:
            if self.in_transaction:
                self.rollback()
        except sqlite3.Error:
            pass

    def shutdown(self):
        try:
            sqlite3.Connection.close(self)
        except sqlite3.Error:
            pass


class MemoryStore(CareMixin, GraphMixin, AdminMixin, VecMixin, SegMixin):
    def __init__(self, db_path: str, wal: bool = True):
        self.emb_model = ""          # v5.3：当前用的向量模型；插件启动时填上，换了模型旧向量不混着比
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.wal = wal
        self._tl = threading.local()
        self._conns: List[sqlite3.Connection] = []
        self._conns_lock = threading.Lock()
        self.fts = False
        self.fts_error = ""
        self._init()

    def _conn(self) -> sqlite3.Connection:
        c = getattr(self._tl, "c", None)
        if c is None:
            # v5.17.2.4 check_same_thread=False：每条连接照旧只在建它的线程里用，但卸载时要在别的线程里把它们关掉
            c = sqlite3.connect(str(self.path), timeout=10, factory=_ReusedConn, check_same_thread=False)
            c.row_factory = sqlite3.Row
            try:
                c.execute("PRAGMA busy_timeout=10000")
                if self.wal:
                    c.execute("PRAGMA synchronous=NORMAL")
            except sqlite3.DatabaseError:
                pass
            self._tl.c = c
            with self._conns_lock:
                self._conns.append(c)
        return c

    def close(self) -> None:
        """真关掉所有线程的连接（插件卸载时调）。"""
        with self._conns_lock:
            conns, self._conns = self._conns, []
        for c in conns:
            c.shutdown()
        self._tl = threading.local()

    def _init(self) -> None:
        c = self._conn()
        try:
            if self.wal:
                # v4：WAL 让读写并发不互锁（回复时检索、后台提取同时跑也不崩）。
                # 手机 /sdcard 这类 FUSE 盘不支持就退回默认日志模式。
                try:
                    c.execute("PRAGMA journal_mode=WAL")
                    c.execute("PRAGMA synchronous=NORMAL")
                except sqlite3.DatabaseError:
                    pass
            c.executescript(DDL)
            c.executescript(V4_DDL)
            self._migrate(c)
            c.commit()
        finally:
            c.close()
        self._init_fts()
        self._init_vec()
        self._init_seg()

    def _init_fts(self) -> None:
        """v4：FTS5 trigram 全文索引（中文可用，C 实现，全库检索不卡）。
        老 SQLite 不支持就 fts=False，检索自动退回关键词扫描。"""
        c = self._conn()
        try:
            c.executescript(FTS_DDL)
            # v5.17.2.5 真读一次：库是在新 SQLite 上建的、换到不认 trigram 的老环境时，「IF NOT EXISTS」直接过了，
            # 到写入时触发器才报 no such tokenizer，记一条、删一条全都失败
            c.execute("SELECT rowid FROM memories_fts WHERE memories_fts MATCH '\"abc\"' LIMIT 0").fetchall()
            built = c.execute("SELECT value FROM state WHERE key='fts_built'").fetchone()
            if not built:
                c.execute("INSERT INTO memories_fts(memories_fts) VALUES ('rebuild')")
                c.execute("INSERT OR REPLACE INTO state(key, value) VALUES ('fts_built', '1')")
            c.commit()
            self.fts = True
        except sqlite3.DatabaseError as exc:
            self.fts = False
            self.fts_error = str(exc)
            try:
                c.rollback()
                for t_ in ("mem_fts_ai", "mem_fts_ad", "mem_fts_au"):
                    c.execute(f"DROP TRIGGER IF EXISTS {t_}")      # 触发器留着，写入会一直失败
                c.execute("DELETE FROM state WHERE key='fts_built'")  # 以后环境好了重建一遍
                c.commit()
            except sqlite3.DatabaseError:
                pass
        finally:
            c.close()

    def rebuild_fts(self) -> bool:
        if not self.fts:
            self._init_fts()
            return self.fts
        c = self._conn()
        try:
            c.execute("INSERT INTO memories_fts(memories_fts) VALUES ('rebuild')")
            c.commit()
            return True
        except sqlite3.DatabaseError:
            return False
        finally:
            c.close()

    def _migrate(self, c) -> None:
        """v3.3：旧库无损迁移。缺列补列，valid_at 回填 created_at。"""
        cols = {r[1] for r in c.execute("PRAGMA table_info(memories)")}
        for name, typ in _MEM_NEW_COLS.items():
            if name not in cols:
                c.execute(f"ALTER TABLE memories ADD COLUMN {name} {typ}")
        c.execute("UPDATE memories SET valid_at=created_at WHERE valid_at IS NULL")
        # v4：固有重要度回填 = 当前强度（旧库只有一个值，只能这样估）
        c.execute("UPDATE memories SET weight=importance WHERE weight IS NULL")
        # v5.17.2.4 进回收站 / 标误记的时间（所有删的路径都经过 status，用触发器写，不用每处都改）
        c.execute("CREATE TRIGGER IF NOT EXISTS mem_deleted_at AFTER UPDATE OF status ON memories"
                  " WHEN new.status IN ('deleted','mistaken') AND old.status NOT IN ('deleted','mistaken')"
                  " BEGIN UPDATE memories SET deleted_at=CAST(strftime('%s','now') AS REAL) WHERE id=new.id; END")
        c.execute("CREATE TRIGGER IF NOT EXISTS mem_restored AFTER UPDATE OF status ON memories"
                  " WHEN new.status='active' AND old.status<>'active'"
                  " BEGIN UPDATE memories SET deleted_at=NULL WHERE id=new.id; END")
        c.execute("CREATE INDEX IF NOT EXISTS idx_mem_seg ON memories(seg_id)")

    # ─────────────────────────────── 记忆写入
    def add(self, text: str, owner: str = "", kind: str = "episodic",
            importance: float = 0.5, topic: str = "",
            sentiment: Optional[str] = None, valence: Optional[float] = None,
            arousal: Optional[float] = None, embedding: Optional[List[float]] = None,
            embedding_model: str = "", source: str = "", dedup: bool = True) -> int:
        return self.add_ex(text, owner, kind, importance, topic, sentiment, valence, arousal,
                           embedding, embedding_model, source, dedup)[0]

    def add_ex(self, text: str, owner: str = "", kind: str = "episodic",
               importance: float = 0.5, topic: str = "",
               sentiment: Optional[str] = None, valence: Optional[float] = None,
               arousal: Optional[float] = None, embedding: Optional[List[float]] = None,
               embedding_model: str = "", source: str = "", dedup: bool = True) -> Tuple[int, bool]:
        """写入一条。返回 (id, 是否并进了已有的那条)。

        去重：一字不差的 → 加固原来那条；v5.1 起「意思一样、没带新信息」的也并进去
        （去掉标点虚字后一样、被旧的包含、向量很近且字面沾边；否定或数字不同绝不并）。"""
        text = (text or "").strip()
        if not text:
            return 0, False
        importance = max(0.0, min(1.0, float(importance)))
        now = time.time()
        c = self._conn()
        try:
            # 去重：同 owner 同文本已有活跃记忆 → 加固一次，返回原 id，不重复落库
            dup = c.execute(
                "SELECT id FROM memories WHERE owner=? AND text=? AND status='active'",
                (owner, text),
            ).fetchone()
            if not dup and dedup:
                hit = self._near_dup(c, text, owner, kind, embedding)
                dup = (hit,) if hit else None
            if dup:
                mid = int(dup[0])
                c.execute(
                    "UPDATE memories SET access_count=access_count+1, last_access_at=?"
                    " WHERE id=?", (now, mid),
                )
                c.commit()
                return mid, True
            cur = c.execute(
                "INSERT INTO memories (owner, text, kind, topic, importance, created_at,"
                " sentiment, valence, arousal, embedding, embedding_model, source, weight)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (owner, text, kind, topic, importance, now,
                 sentiment, valence, arousal,
                 pack_vec(embedding) if embedding else None,
                 embedding_model, source, importance),
            )
            mid = int(cur.lastrowid or 0)
            # v4：自动挂到已知实体（离线可用，不调模型）
            for (eid,) in c.execute(
                    "SELECT id FROM entities WHERE owner=? AND length(name)>=2"
                    " AND instr(?, name)>0", (owner, text)).fetchall():
                c.execute("INSERT OR IGNORE INTO memory_entities VALUES (?, ?)", (mid, eid))
            c.commit()
        finally:
            c.close()
        # v5.2：书名号里的作品名（《三体》《晴天》）自动记成「作品」，不调模型
        for title in _TITLE_RE.findall(text)[:3]:
            title = title.strip()
            if 2 <= len(title) <= 20:
                try:
                    eid = self.entity_upsert(title, owner, "作品")
                    if eid:
                        cc = self._conn()
                        try:
                            cc.execute("INSERT OR IGNORE INTO memory_entities VALUES (?, ?)", (mid, eid))
                            cc.commit()
                        finally:
                            cc.close()
                except sqlite3.DatabaseError:
                    pass
        cb = getattr(self, "on_write", None)       # v5.16 脑图：新写进一条（插件那边记一笔；失败不影响写入）
        if cb and mid:
            try:
                cb(owner, mid, kind, source or "")
            except Exception:
                pass
        return mid, False

    # ── v5.2 检索的小帮手
    _DF_SAMPLE = 4000

    def _df(self, c, owner: str, grams: List[str]) -> Tuple[Dict[str, int], int]:
        """每个词在这个人的有效记忆里出现在几条里。库大了按 id 等距抽样再按比例放大（一次 SQL）。"""
        n = c.execute("SELECT COUNT(*) FROM memories WHERE owner=? AND status='active' AND invalid_at IS NULL",
                      (owner,)).fetchone()[0] or 0
        step = max(1, int(n) // self._DF_SAMPLE + (1 if int(n) % self._DF_SAMPLE else 0)) if n > self._DF_SAMPLE else 1
        # 随机抽样（不用 id 取模：有规律的数据会跟步长「共振」，整类词一条都抽不到）
        row = c.execute("SELECT COUNT(*)" + "".join(", SUM(instr(lower(text), ?)>0)" for _ in grams) +
                        " FROM memories WHERE owner=? AND status='active' AND invalid_at IS NULL"
                        + (" AND (abs(random()) % ?)=0" if step > 1 else ""),
                        grams + [owner] + ([step] if step > 1 else [])).fetchone()
        sampled = int(row[0] or 0)
        scale = (n / sampled) if (step > 1 and sampled) else 1.0
        return {g: int(round((v or 0) * scale)) if v else 0 for g, v in zip(grams, row[1:])}, int(n)

    def _successor(self, c, mid: int, hops: int = 6) -> int:
        """顺着取代链找到现在还有效的那条。"""
        cur, seen, own = mid, set(), None
        for _ in range(hops):
            if cur in seen:
                return 0
            seen.add(cur)
            r = c.execute("SELECT id, invalid_at, superseded_by, status, owner FROM memories WHERE id=?", (cur,)).fetchone()
            if not r or r["status"] != "active":
                return 0
            if own is None:
                own = r["owner"]
            elif r["owner"] != own:          # v5.17.2.4 链子不跨人（导入的旧库编号可能指到别人那条）
                return 0
            if r["invalid_at"] is None:
                return int(r["id"])
            if not r["superseded_by"]:
                return 0
            cur = int(r["superseded_by"])
        return 0

    def _typo_entities(self, c, owner: str, query: str) -> List[int]:
        """查询里跟人/物/作品名只差一个字的片段 → 那些实体的 id。这一段本身在库里出现过就不算（那是另一个词）。"""
        qn = norm_text(query)
        if len(qn) < 2:
            return []
        names = c.execute("SELECT id, name FROM entities WHERE owner=? AND length(name) BETWEEN 2 AND 8",
                          (owner,)).fetchall()
        names += c.execute("SELECT e.id, a.alias FROM aliases a JOIN entities e ON e.owner=a.owner AND e.name=a.canonical"
                           " WHERE a.owner=? AND length(a.alias) BETWEEN 2 AND 8", (owner,)).fetchall()
        out: List[int] = []
        for eid, name in names:
            nm = norm_text(name)
            if len(nm) < 2 or nm in qn:
                continue
            lens = (len(nm),) if len(nm) == 2 else (len(nm) - 1, len(nm), len(nm) + 1)
            hit = ""
            for L in lens:
                for i in range(0, len(qn) - L + 1):
                    w = qn[i:i + L]
                    if not _edit1(w, nm):
                        continue
                    if len(nm) == 2 and not (w[0] == nm[0] or w[1] == nm[1]):
                        continue
                    if set(w) & STOP_CHARS and len(nm) == 2:
                        # v5.9.1：「旺才」→「旺财」。对上的那个字够特别（不是虚字、不是常用动词），
                        # 打错的那个是「才、在、是」这类虚字（拼音输入法最常见的错法），也算
                        same, diff = (w[0], w[1]) if w[0] == nm[0] else (w[1], w[0])
                        if not (same not in STOP_CHARS and same not in NON_ANCHOR and diff in STOP_CHARS
                                and not (set(nm) & STOP_CHARS)):
                            continue
                    hit = w
                    break
                if hit:
                    break
            if not hit:
                continue
            seen = c.execute("SELECT 1 FROM memories WHERE owner=? AND status='active' AND instr(lower(text), ?)>0"
                             " LIMIT 1", (owner, hit)).fetchone()
            if not seen and eid not in out:
                out.append(int(eid))
        return out[:4]

    def _near_dup(self, c, text: str, owner: str, kind: str,
                  embedding: Optional[List[float]] = None) -> int:
        """找一条「意思一样」的现存记忆（同类、有效、没失效）。找不到返回 0。"""
        group = _DEDUP_KIND.get(kind, kind)
        kinds = [k for k, g in _DEDUP_KIND.items() if g == group] or [kind]
        where = ("m.owner=? AND m.status='active' AND m.invalid_at IS NULL AND m.kind IN (%s)"
                 % ",".join("?" * len(kinds)))
        args: List[Any] = [owner] + kinds
        cands: Dict[int, Optional[float]] = {}
        if self.fts:
            expr = fts_expr([normalize(text)] + [sg for sg in _segments(text) if len(sg) >= 3])
            if expr:
                try:
                    for (mid,) in c.execute(
                            "SELECT m.id FROM memories_fts f JOIN memories m ON m.id=f.rowid"
                            " WHERE memories_fts MATCH ? AND " + where +
                            " ORDER BY bm25(memories_fts) LIMIT 15", [expr] + args):
                        cands[mid] = None
                except sqlite3.OperationalError:
                    pass
        else:
            for sg in [x for x in _segments(text) if len(x) >= 2][:3]:
                for (mid,) in c.execute("SELECT m.id FROM memories m WHERE " + where +
                                        " AND instr(m.text, ?)>0 ORDER BY m.id DESC LIMIT 10",
                                        args + [sg]):
                    cands[mid] = None
        if embedding:
            try:
                for cs, mid in self.vec_candidates(c, embedding, where, args, owner, 5, 0.85):
                    cands[mid] = cs
            except sqlite3.DatabaseError:
                pass
        if not cands:
            return 0
        ids = list(cands)
        rows = c.execute("SELECT id, text FROM memories WHERE id IN (%s)" % ",".join("?" * len(ids)),
                         ids).fetchall()
        for mid, old in rows:
            if near_duplicate(text, old, cands.get(mid)):
                return int(mid)
        return 0

    # ─────────────────────────────── 召回（加权）
    def search(self, query: str, owner: str = "", limit: int = 4,
               query_vec: Optional[List[float]] = None,
               current_valence: Optional[float] = None,
               candidates: int = 200,
               extra_queries: Optional[List[str]] = None,
               include_hidden: bool = False,
               context: Optional[List[str]] = None,
               min_rel: float = 0.0,
               diverse: bool = False,
               explain: bool = False,
               now: Optional[float] = None,
               rel_cut: float = 0.0) -> List[Dict[str, Any]]:
        """v5.1 混合检索（纯标准库）：

        各路分别排名 → 加权 RRF 融合 → 乘重要度、记忆强度、新鲜度、心境一致、可信度：
          全文    FTS5 trigram（BM25，全库）；查询里 ≥3 字的实词片段也拆出来查
          短词    <3 字的词、两个字的实词（「小橘」「吃药」），LIKE 全库
          人和物  查询里提到的实体 → 挂在它下面的记忆
          向量    int8 索引；库大了按聚类只扫最近的几簇（见本文件开头的向量索引）
          时间    「昨天 / 上周五 / 去年 / 前几天」→ 那段时间记下的
          上下文  这句有指代或太短（「它还好吗」）→ 用前几句提到的人和物再找一遍
          模糊    前面都没几条时，错别字 / 二元组兜底

        min_rel > 0：每条要过「绝对相关」门槛（查询实词覆盖度、向量余弦、实体 / 时间命中取最大），
        不够的不返回——宁可少想起，也不硬塞一件不相干的事。置顶的不受门槛限制。
        diverse：MMR，意思差不多的几条只留最好的那条在前面。
        rel_cut（v5.9.1）：第一条之后的，分数不到第一条的这个比例就不放（不硬凑满 limit 条）。注入用 0.8。
        v5.9.1 另加三路：近义（内置的常见说法表）、绕弯（「我住的地方」→ 图谱里住在哪 → 那里的记忆）、
        钩子词（整理时写下的「他以后可能这么说」）。
        explain：每条带 _why（各路名次、覆盖度、余弦、心情加成……），面板「为什么想起这条」用。
        支持语法："精确短语"  -排除词  #标签
        """
        now = now if now is not None else time.time()
        q = parse_query(query)
        terms = [t for t in [q["text"]] + [normalize(x) for x in (extra_queries or [])] if t]
        hide = "" if include_hidden else " AND m.hidden=0"
        base_where = ("m.owner=? AND m.status='active' AND m.invalid_at IS NULL"
                      " AND (m.expires_at IS NULL OR m.expires_at>?)" + hide)
        filt_sql, filt_args = "", []
        # v5.17.2.5 用 instr 不用 LIKE：查询里带 % _（「100%」「a_b」）不会被当成通配符
        for p in q["phrases"]:
            filt_sql += " AND instr(lower(m.text), ?)>0"
            filt_args.append(p.lower())
        for x in q["exclude"]:
            filt_sql += " AND instr(lower(m.text), ?)=0"
            filt_args.append(x.lower())
        for tg in q["tags"]:
            filt_sql += " AND instr(',' || m.tags || ',', ?)>0"
            filt_args.append("," + tg + ",")
        where = base_where + filt_sql
        wargs: List[Any] = [owner, now] + filt_args
        routes: List[Tuple[str, List[int], float]] = []
        segs: List[str] = []
        for t in terms:
            for sg in _segments(t):
                if sg not in segs:
                    segs.append(sg)
        window = parse_when_ext(q["text"], now, parse_when) if q["text"] else None
        # 只有说到「过去」（昨天、上周、去年…）才算在回忆那段时间。「今天、这几天」是当下，
        # 闲聊里到处都是（「今天天气不错」），只帮着排序，不能单凭它过门槛
        lt0 = time.localtime(now)
        today0 = time.mktime((lt0.tm_year, lt0.tm_mon, lt0.tm_mday, 0, 0, 0, 0, 0, -1))
        time_strong = bool(window) and window[1] <= today0 + 1
        ctx_text = ""
        if context and q["text"] and needs_context(q["text"]):
            ctx_text = " ".join(str(x) for x in context[-4:] if x)[-300:]
        vec_cos: Dict[int, float] = {}
        ctx_lex: set = set()
        old_hit: Dict[int, Tuple[float, str]] = {}
        typo_hit: set = set()
        lim = 3
        q_bi: List[str] = []
        q_uni: List[str] = []
        df: Dict[str, int] = {}
        n_docs = 0
        ent_hit: set = set()
        ctx_hit: set = set()
        time_hit: set = set()
        filt_hit: set = set()
        syn_hit: set = set()
        relh_hit: set = set()
        hook_hit: Dict[int, float] = {}
        c = self._conn()
        try:
            # 全文
            if self.fts and terms:
                expr = fts_expr(terms + q["phrases"] + [sg for sg in segs if len(sg) >= 3])
                if expr:
                    try:
                        rows = c.execute(
                            "SELECT m.id FROM memories_fts f JOIN memories m ON m.id=f.rowid"
                            " WHERE memories_fts MATCH ? AND " + where +
                            " ORDER BY bm25(memories_fts) LIMIT 60",
                            [expr] + wargs).fetchall()
                        if rows:
                            routes.append(("全文", [r[0] for r in rows], 1.0))
                    except sqlite3.OperationalError:
                        pass
            # 只有语法过滤、没有正文（如只写了 #标签）→ 直接按过滤条件列
            if not terms and (q["phrases"] or q["tags"]):
                rows = c.execute("SELECT m.id FROM memories m WHERE " + where +
                                 " ORDER BY m.pinned DESC, m.importance DESC LIMIT 60",
                                 wargs).fetchall()
                routes.append(("过滤", [r[0] for r in rows], 1.0))
                filt_hit = {r[0] for r in rows}
            # 字面：查询拆成二元组，先一次扫出每个词在库里出现几条（词频），
            # 再拿最罕见的几个去捞——「晋升」「考研」「吉他」比「喜欢」「地铁」更说明在聊什么
            q_bi, q_uni = query_grams(" ".join(terms)) if terms else ([], [])
            c_bi, c_uni = query_grams(ctx_text) if ctx_text else ([], [])
            grams = list(dict.fromkeys(q_bi + q_uni + c_bi + c_uni))[:40]
            df: Dict[str, int] = {}
            n_docs = 0
            if grams:
                df, n_docs = self._df(c, owner, grams)
            lim = anchor_df(n_docs) if n_docs else 3
            for name, bi, uni, w in (("字面", q_bi, q_uni, 1.0), ("上下文字面", c_bi, c_uni, 0.6)):
                probe = sorted((g for g in bi if 0 < df.get(g, 0) <= max(lim * 3, 10)), key=lambda g: df[g])[:6]
                if len(uni) == 1 and not probe and 0 < df.get(uni[0], 0) and uni[0] not in NON_ANCHOR:
                    probe = uni[:1]
                if not probe:
                    continue
                rows = c.execute("SELECT m.id, m.text FROM memories m WHERE " + where + " AND (" +
                                 " OR ".join("instr(lower(m.text), ?)>0" for _ in probe) + ")"
                                 " ORDER BY m.importance DESC LIMIT 120", wargs + probe).fetchall()
                sc = sorted(((lex_rel(r[1], bi, uni, df, n_docs)[0], r[0]) for r in rows), reverse=True)
                sc = [(v, i) for v, i in sc if v > 0]
                if sc:
                    routes.append((name, [i for _, i in sc[:60]], w))
                    if name == "上下文字面":
                        ctx_lex = {i for v, i in sc if v >= 0.65}
            # 说法变了：这句对上的是一条已经被取代的旧说法（「我住朝阳那会儿」）→ 想起现在的说法
            if q_bi:
                probe = [g for g in q_bi if _anchor_ok(g)][:8]
                if probe:
                    rows = c.execute(
                        "SELECT m.id, m.text, m.superseded_by FROM memories m WHERE m.owner=? AND m.status='active'"
                        " AND m.invalid_at IS NOT NULL AND m.superseded_by IS NOT NULL AND (" +
                        " OR ".join("instr(lower(m.text), ?)>0" for _ in probe) + ") LIMIT 40",
                        [owner] + probe).fetchall()
                    lst = []
                    for oid, otext, nxt in rows:
                        t_ = norm_text(otext)
                        anc = [g for g in probe if g in t_ and df.get(g, 0) <= lim]
                        if not anc:
                            continue
                        cur = self._successor(c, int(nxt))
                        if cur and cur not in old_hit:
                            old_hit[cur] = (min(0.7, 0.6 + 0.05 * (len(anc) - 1)), safe_text(otext)[:40])
                            lst.append(cur)
                    if lst:
                        ok = {r[0] for r in c.execute("SELECT m.id FROM memories m WHERE m.id IN (%s) AND %s"
                                                      % (",".join("?" * len(lst)), where), lst + wargs)}
                        lst = [i for i in lst if i in ok]
                        if lst:
                            routes.append(("旧说法", lst, 0.9))
            # 错别字：查询里有一段跟某个人/物/作品名只差一个字，而这段本身库里从没出现过（「三休」→《三体》）
            if q["text"]:
                typo_ents = self._typo_entities(c, owner, q["text"])
                if typo_ents:
                    rows = c.execute(
                        "SELECT DISTINCT m.id FROM memory_entities me JOIN memories m ON m.id=me.memory_id"
                        " WHERE me.entity_id IN (%s) AND %s ORDER BY m.importance DESC LIMIT 60"
                        % (",".join("?" * len(typo_ents)), where), list(typo_ents) + wargs).fetchall()
                    if rows:
                        routes.append(("错别字", [r[0] for r in rows], 0.8))
                        typo_hit.update(r[0] for r in rows)
            # v5.9.1 近义：「没睡好」→ 写着「失眠」的；「我妈」→「他妈妈」
            if q["text"]:
                sp = syn_probes(q["text"])
                if sp:
                    rows = c.execute("SELECT m.id FROM memories m WHERE " + where + " AND (" +
                                     " OR ".join("instr(lower(m.text), ?)>0" for _ in sp) + ")"
                                     " ORDER BY m.importance DESC LIMIT 60", wargs + sp).fetchall()
                    if rows:
                        routes.append(("近义", [r[0] for r in rows], 0.8))
                        syn_hit.update(r[0] for r in rows)
            # v5.9.1 绕弯：「我住的地方」「我领导」「我家猫」→ 图谱里他的关系 → 那个人/地方/宠物的记忆
            if q["text"]:
                hints = rel_hints(q["text"])
                if hints:
                    me = [x for x in dict.fromkeys([getattr(self, "you_name", "") or "他", "他", "我"]) if x]
                    lst: List[int] = []
                    for rels, fb in hints:
                        dsts = [r[0] for r in c.execute(
                            "SELECT DISTINCT dst FROM relations WHERE owner=? AND invalid_at IS NULL AND src IN (%s)"
                            " AND (%s)" % (",".join("?" * len(me)), " OR ".join("instr(rel, ?)>0" for _ in rels)),
                            [owner] + me + list(rels)).fetchall()]
                        if dsts:
                            rows = c.execute(
                                "SELECT DISTINCT m.id FROM entities e JOIN memory_entities me ON me.entity_id=e.id"
                                " JOIN memories m ON m.id=me.memory_id WHERE e.owner=? AND e.name IN (%s) AND %s"
                                " ORDER BY m.importance DESC LIMIT 30" % (",".join("?" * len(dsts)), where),
                                [owner] + dsts + wargs).fetchall()
                            rows += c.execute(
                                "SELECT m.id FROM memories m WHERE " + where + " AND (" +
                                " OR ".join("instr(m.text, ?)>0" for _ in dsts) + ") ORDER BY m.importance DESC LIMIT 30",
                                wargs + dsts).fetchall()
                        elif fb:
                            words = [w for w in fb if w != "@"]
                            rows = c.execute(
                                "SELECT m.id FROM memories m WHERE " + where + " AND (" +
                                " OR ".join("instr(m.text, ?)>0" for _ in words) + ") ORDER BY m.importance DESC LIMIT 30",
                                wargs + words).fetchall()
                            if "@" in fb and rows:
                                # 顺着走一步：写着「猫」的那条挂着「小橘」→ 小橘的其他记忆
                                seed = [r[0] for r in rows][:10]
                                rows = rows + c.execute(
                                    "SELECT DISTINCT m.id FROM memory_entities a JOIN memory_entities b ON b.entity_id=a.entity_id"
                                    " JOIN memories m ON m.id=b.memory_id WHERE a.memory_id IN (%s) AND %s"
                                    " ORDER BY m.importance DESC LIMIT 30" % (",".join("?" * len(seed)), where),
                                    seed + wargs).fetchall()
                        else:
                            rows = []
                        for r in rows:
                            if r[0] not in lst:
                                lst.append(r[0])
                    if lst:
                        routes.append(("绕弯", lst, 0.9))
                        relh_hit.update(lst)
            # v5.9.1 钩子词：这句里整个出现了某条记忆的「别的说法」（「轻了」→ 他在减肥）
            if q["text"]:
                qn_ = norm_text(q["text"]).lower()
                hl = []
                for mid_h, hk in c.execute("SELECT m.id, m.hooks FROM memories m WHERE " + where +
                                           " AND m.hooks!='' LIMIT 5000", wargs).fetchall():
                    best = 0.0
                    for w_ in str(hk or "").split(","):
                        w_ = w_.strip().lower()
                        # 单个字的（「牙」→ 拔智齿）照旧在句子里出现就算，只是给的分低一点（0.5）
                        if w_ and w_ in qn_:
                            best = max(best, 0.7 if len(w_) >= 2 else 0.5)
                    if best:
                        hook_hit[mid_h] = best
                        hl.append((best, mid_h))
                if hl:
                    hl.sort(reverse=True)
                    routes.append(("钩子词", [i for _, i in hl[:60]], 0.9))
            # 短词 / 没有 FTS 时的 LIKE（全库，C 层扫描）
            shorts = [t for t in terms if len(t) < 3] if self.fts else list(terms)
            for t in shorts[:5]:
                rows = c.execute("SELECT m.id FROM memories m WHERE " + where +
                                 " AND instr(lower(m.text), ?)>0 ORDER BY m.importance DESC LIMIT 60",
                                 wargs + [t.lower()]).fetchall()
                if rows:
                    routes.append(("短词", [r[0] for r in rows], 0.8))
            # 人和物（查询里的）+ 上下文里的（只在这句说不清的时候）
            for src, text_, w, bucket in (("人和物", " ".join(terms), 1.0, ent_hit),
                                          ("上下文", normalize(ctx_text), 0.7, ctx_hit)):
                if not text_:
                    continue
                ents = c.execute(
                    "SELECT id FROM entities WHERE owner=? AND length(name)>=2"
                    " AND instr(?, lower(name))>0", (owner, text_)).fetchall()
                if src == "上下文" and ents:
                    have_q = {r[0] for r in c.execute(
                        "SELECT id FROM entities WHERE owner=? AND length(name)>=2"
                        " AND instr(?, lower(name))>0", (owner, " ".join(terms))).fetchall()}
                    ents = [e for e in ents if e[0] not in have_q]
                if ents:
                    rows = c.execute(
                        "SELECT DISTINCT m.id FROM memory_entities me JOIN memories m"
                        " ON m.id=me.memory_id WHERE me.entity_id IN (%s) AND %s"
                        " ORDER BY m.importance DESC LIMIT 60"
                        % (",".join("?" * len(ents)), where),
                        [e[0] for e in ents] + wargs).fetchall()
                    if rows:
                        routes.append((src, [r[0] for r in rows], w))
                        bucket.update(r[0] for r in rows)
            # 时间
            if window:
                rows = c.execute("SELECT m.id FROM memories m WHERE " + where +
                                 " AND ((m.created_at>=? AND m.created_at<?) OR (m.valid_at>=? AND m.valid_at<?))"
                                 " AND m.kind NOT IN ('reflection') ORDER BY m.importance DESC, m.created_at DESC"
                                 " LIMIT 60", wargs + [window[0], window[1], window[0], window[1]]).fetchall()
                if rows:
                    routes.append(("时间", [r[0] for r in rows], 1.0 if time_strong else 0.4))
                    if time_strong:
                        time_hit = {r[0] for r in rows}
            # 向量
            qv = array.array("f", query_vec) if query_vec else None
            if qv is not None:
                vs = self.vec_candidates(c, qv, where, wargs, owner, 60, 0.3)
                if vs:
                    routes.append(("向量", [i for _, i in vs], 1.0))
                    vec_cos = {i: cs for cs, i in vs}
            # 模糊兜底：前面几路命中太少时，扫高权重的一批做错别字 / 二元组
            have = {i for _, lst, _ in routes for i in lst}
            if terms and len(have) < max(limit, 3):
                rows = c.execute(
                    "SELECT m.id, m.text FROM memories m WHERE " + where +
                    " ORDER BY m.pinned DESC, m.importance DESC, m.created_at DESC LIMIT ?",
                    wargs + [max(candidates, 300)]).fetchall()
                fz = []
                for r in rows:
                    if r[0] in have:
                        continue
                    sim = max(max(text_similarity(t, r[1]), fuzzy_similarity(t, r[1])) for t in terms)
                    if sim > 0:
                        fz.append((sim, r[0]))
                fz.sort(reverse=True)
                if fz:
                    routes.append(("模糊", [i for _, i in fz[:60]], 0.6))

            fused: Dict[int, float] = {}
            ranks: Dict[int, Dict[str, int]] = {}
            for name, lst, w in routes:
                for rank, mid in enumerate(lst):
                    fused[mid] = fused.get(mid, 0.0) + w / (RRF_K + rank + 1)
                    rk = ranks.setdefault(mid, {})
                    if name not in rk:
                        rk[name] = rank + 1
            if not fused:
                return []
            ids = list(fused)
            cols = ("id, owner, text, kind, topic, importance, created_at,"
                    " last_access_at, access_count, sentiment, valence, arousal,"
                    " embedding_model, status, source, valid_at, invalid_at, superseded_by,"
                    " tags, pinned, favorite, hidden, confidence, weight, locked,"
                    " expires_at, evidence, quote")
            if qv is not None:
                cols += ", embedding"
            rows = []
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                rows += c.execute("SELECT %s FROM memories WHERE id IN (%s)"
                                  % (cols, ",".join("?" * len(chunk))), chunk).fetchall()
        finally:
            c.close()

        top = max(fused.values())
        uq = unit(qv) if qv is not None else None
        cur_model = getattr(self, "emb_model", "") or ""
        units: Dict[int, Any] = {}
        scored = []
        for r in rows:
            d = dict(r)
            blob = d.pop("embedding", None) if qv is not None else None
            cos = vec_cos.get(d["id"])
            if blob and cur_model and (d.get("embedding_model") or "") not in ("", cur_model):
                blob = None          # v5.3：别的模型算的向量，跟这次的查询向量不在一个空间里，不能比
            if uq is not None and blob:
                mv = unpack_vec(blob)
                um = unit(mv) if mv is not None and len(mv) == len(uq) else None
                if um is not None:
                    units[d["id"]] = um
                    cos = dot(uq, um)
            if cos is not None:
                sim = cos
            else:
                sim = max([max(text_similarity(t, d["text"]), fuzzy_similarity(t, d["text"]))
                           for t in terms] or [0.0])
                if q["phrases"] or q["tags"]:
                    sim = max(sim, 0.5)
            cover, anchors = lex_rel(d["text"], q_bi, q_uni, df, n_docs) if (q_bi or q_uni) else (0.0, [])
            if cover and not anchors:
                # v5.9.1：只碰上一个字（「你在干嘛」的「干」碰上「干得好累」）不算证据
                tn_ = norm_text(d["text"])
                if not any(b in tn_ for b in q_bi) and sum(1 for u in q_uni if u in tn_) <= 1:
                    cover = 0.0
            cos_rel = min(1.0, max(0.0, ((cos or 0.0) - 0.35) / 0.35)) if cos is not None else 0.0
            mid_ = d["id"]
            rel_abs = max(cover, cos_rel,
                          0.75 if mid_ in ent_hit else 0.0,
                          0.55 if mid_ in ctx_hit else 0.0,
                          0.5 if mid_ in ctx_lex else 0.0,
                          old_hit[mid_][0] if mid_ in old_hit else 0.0,
                          0.6 if mid_ in typo_hit else 0.0,
                          0.6 if mid_ in time_hit else 0.0,
                          0.6 if mid_ in syn_hit else 0.0,
                          0.7 if mid_ in relh_hit else 0.0,
                          hook_hit.get(mid_, 0.0),
                          1.0 if mid_ in filt_hit else 0.0,
                          0.5 if (q["phrases"] or q["tags"]) else 0.0)
            if min_rel > 0 and rel_abs < min_rel and not d.get("pinned"):
                continue
            # 排序用的相关度：门槛看「最强的那一条证据」，排序把证据叠起来（字面 + 同一个人/物 + 时间对得上）
            rank_rel = min(1.0, max(cover, cos_rel, old_hit[mid_][0] if mid_ in old_hit else 0.0,
                                    0.5 if mid_ in typo_hit else 0.0, 0.5 if mid_ in syn_hit else 0.0,
                                    0.6 if mid_ in relh_hit else 0.0, hook_hit.get(mid_, 0.0) * 0.9)
                           + (0.25 if mid_ in ent_hit else 0.0)
                           + (0.15 if mid_ in time_hit else 0.0)
                           + (0.15 if (mid_ in ctx_hit or mid_ in ctx_lex) else 0.0)
                           + (0.5 if mid_ in filt_hit else 0.0))
            rel = fused[mid_] / top
            imp = float(d["importance"] or 0.5)
            wgt = float(d["weight"] if d["weight"] is not None else imp)
            age_days = max(0.0, (now - float(d["created_at"] or now)) / 86400.0)
            recency = 1.0 if age_days <= 3 else max(0.35, 1.0 - (age_days - 3) * 0.01)
            if d["kind"] not in ("episodic", "reflection"):
                recency = 1.0          # v5.1：事实、偏好、忌讳不会因为记得早就不重要
            mood = 1.0
            if current_valence is not None and d["valence"] is not None:
                if (float(d["valence"]) * current_valence) >= 0 and abs(float(d["valence"])) > 0.2:
                    mood = 1.15
            conf = _CONF_FACTOR.get(d.get("confidence") or "", 1.0)
            # 相关性为主；记得牢（importance）、本身重要（weight）、新鲜度为辅
            score = (0.32 * rel + 0.30 * rank_rel + 0.13 * max(sim, 0.0) + 0.10 * imp
                     + 0.07 * wgt + 0.08 * recency) * mood * conf
            d["_rel"] = round(rel_abs, 4)
            d["_direct"] = bool(cover >= 0.65 or mid_ in ent_hit or mid_ in typo_hit)   # 这句直接提到了
            if explain:
                d["_why"] = {"routes": ranks.get(mid_, {}), "cover": round(cover, 3), "anchors": anchors,
                             "cos": None if cos is None else round(cos, 3),
                             "entity": mid_ in ent_hit, "context": mid_ in ctx_hit, "time": mid_ in time_hit,
                             "old": old_hit[mid_][1] if mid_ in old_hit else "", "typo": mid_ in typo_hit,
                             "syn": mid_ in syn_hit, "detour": mid_ in relh_hit, "hook": hook_hit.get(mid_, 0.0),
                             "mood": mood, "conf": conf, "rel": round(rel_abs, 3), "rank_rel": round(rank_rel, 3),
                             "fused": round(rel, 3), "score": round(score, 4)}
            scored.append((score, d, sim, age_days))

        scored.sort(key=lambda x: (0 if x[1].get("pinned") else 1, -x[0]))
        if diverse and len(scored) > limit:
            pins = [x for x in scored if x[1].get("pinned")]
            rest = [x for x in scored if not x[1].get("pinned")][:max(limit * 4, 12)]

            def _sim2(a, b):
                ua, ub = units.get(a[1]["id"]), units.get(b[1]["id"])
                if ua is not None and ub is not None:
                    return max(0.0, dot(ua, ub))
                return bigram_jaccard(a[1]["text"], b[1]["text"])
            picked = mmr(rest, max(0, limit - len(pins)), lambda x: x[0], _sim2)
            scored = pins[:limit] + picked
        if rel_cut > 0:
            top_s = next((x[0] for x in scored if not x[1].get("pinned")), None)
            if top_s is not None:
                first = True
                kept = []
                for x in scored:
                    if x[1].get("pinned"):
                        kept.append(x)
                    elif first:
                        kept.append(x)
                        first = False
                    elif x[0] >= rel_cut * top_s:
                        kept.append(x)
                scored = kept
        out = []
        for score, d, sim, age_days in scored[:limit]:
            d["_score"] = round(score, 4)
            d["_sim"] = round(sim, 4)
            d["_age_days"] = round(age_days, 2)
            d["_phase"] = phase_of(float(d["importance"] or 0.5))
            d["_conf"] = "高" if score >= 0.6 else "中" if score >= 0.4 else "低"
            out.append(d)
        return out

    def touch(self, ids: List[int], thaw_below: float = 0.0, thaw_to: float = 0.45) -> None:
        """被想起 = 加固（+REINFORCE，封顶 REINFORCE_CAP）。
        v5.17.2 thaw_below > 0：已经淡到冻结线以下的，这次是真被问到、翻到了——直接回到 thaw_to（「有点模糊」），
        不再一次只加 0.02（FSRS / BigFatFish：费劲想起来的，记得更牢）。"""
        if not ids:
            return
        now = time.time()
        c = self._conn()
        try:
            for mid in ids:
                row = c.execute(
                    "SELECT importance, access_count, last_access_at FROM memories WHERE id=?",
                    (mid,),
                ).fetchone()
                if not row:
                    continue
                imp = float(row["importance"] or 0.5)
                cnt = int(row["access_count"] or 0)
                last = row["last_access_at"]
                new_imp = imp
                # 被想起 = 加固，但封顶，不许自己跨进保护区
                if imp < PROTECTED:
                    new_imp = max(imp, min(REINFORCE_CAP, imp + REINFORCE))   # v5.17.2.4 0.68～0.70 的不会被想起反而变淡
                    if thaw_below > 0 and imp < thaw_below:
                        new_imp = max(new_imp, min(REINFORCE_CAP, thaw_to))
                c.execute(
                    "UPDATE memories SET importance=?, access_count=?, last_access_at=?"
                    " WHERE id=?",
                    (new_imp, cnt + 1, now, mid),
                )
            c.commit()
        finally:
            c.close()

    # ─────────────────────────────── 衰减
    def decay(self) -> Dict[str, Any]:
        """跑一次艾宾浩斯衰减。返回统计。

        v3.2 修正：drop 按「距上次衰减的真实天数」缩放。
        原来每小时跑一次、每次扣一整天的量，实际遗忘速度是设计的 24 倍。
        上次衰减时间持久化在 state 表，重启后按真实间隔补算，不丢不重。
        首次运行只记时间戳、不衰减。变更合并为单事务批量提交。
        """
        now = time.time()
        c = self._conn()
        changed = 0
        protected = 0
        fresh = 0
        try:
            row = c.execute(
                "SELECT value FROM state WHERE key='last_decay_ts'").fetchone()
            last: Optional[float] = None
            if row and row[0]:
                try:
                    last = float(row[0])
                except (TypeError, ValueError):
                    last = None
            rows = c.execute(
                "SELECT id, importance, weight, created_at, last_access_at, access_count,"
                " sentiment, arousal FROM memories WHERE status='active'"
            ).fetchall()
            elapsed_days = 0.0
            if last is not None:
                elapsed_days = max(0.0, (now - last) / 86400.0)
            updates: List[Tuple[float, int]] = []
            for r in rows:
                imp = float(r["importance"] or 0.5)
                wgt = r["weight"]
                # v4：固有重要度到保护线（底线/忌讳/人设）也不衰减
                if imp >= PROTECTED or (wgt is not None and float(wgt) >= PROTECTED):
                    protected += 1
                    continue
                age_days = max(0.0, (now - float(r["created_at"] or now)) / 86400.0)
                if age_days < FRESH_HOURS / 24.0:
                    fresh += 1
                    continue
                if elapsed_days <= 1e-6:
                    continue
                rate = decay_rate(imp, age_days, int(r["access_count"] or 0),
                                  r["last_access_at"], r["sentiment"], r["arousal"])
                if rate <= 0:
                    continue
                drop = min(imp * rate, MAX_DAILY_DROP) * elapsed_days
                new_imp = max(FLOOR, imp - drop)
                if abs(new_imp - imp) < 1e-9:
                    continue
                updates.append((new_imp, r["id"]))
            if updates:
                c.executemany(
                    "UPDATE memories SET importance=? WHERE id=?", updates)
                changed = len(updates)
            # v4：到期的记忆标记失效（有效期设置）
            c.execute("UPDATE memories SET invalid_at=? WHERE status='active'"
                      " AND invalid_at IS NULL AND expires_at IS NOT NULL AND expires_at<=?",
                      (now, now))
            c.execute(
                "INSERT OR REPLACE INTO state(key, value) VALUES('last_decay_ts', ?)",
                (str(now),))
            c.commit()
        finally:
            c.close()
        return {"scanned": changed + protected + fresh, "changed": changed,
                "protected": protected, "fresh": fresh,
                "elapsed_days": round(elapsed_days, 4)}

    # ─────────────────────────────── 删除 / 改写 / 计数
    def delete(self, mid: int, owner: str = "") -> bool:
        """软删除：status 置为 deleted，数据仍在库里，召回/列表不再出现。"""
        c = self._conn()
        try:
            cur = c.execute(
                "UPDATE memories SET status='deleted'"
                " WHERE id=? AND owner=? AND status='active' AND locked=0",
                (mid, owner),
            )
            c.commit()
            return cur.rowcount > 0
        finally:
            c.close()

    def update_text(self, mid: int, owner: str = "", text: str = "",
                    embedding: Optional[List[float]] = None,
                    embedding_model: str = "") -> bool:
        """改写记忆文本。旧向量随旧文本作废；v3.3：旧文本自动归档到 revisions。"""
        text = (text or "").strip()
        if not text:
            return False
        c = self._conn()
        try:
            old = c.execute(
                "SELECT text FROM memories WHERE id=? AND owner=? AND status='active'"
                " AND locked=0", (mid, owner),
            ).fetchone()
            if not old:
                return False
            if old[0] != text:
                c.execute(
                    "INSERT INTO revisions (memory_id, old_text, new_text, ts, source)"
                    " VALUES (?,?,?,?,?)", (mid, old[0], text, time.time(), "update"),
                )
            cur = c.execute(
                "UPDATE memories SET text=?, embedding=?, embedding_model=?"
                " WHERE id=? AND owner=? AND status='active'",
                (text,
                 pack_vec(embedding) if embedding else None,
                 embedding_model if embedding else "",
                 mid, owner),
            )
            c.commit()
            return cur.rowcount > 0
        finally:
            c.close()

    def count(self, owner: str = "") -> int:
        c = self._conn()
        try:
            return int(c.execute(
                "SELECT COUNT(*) FROM memories"
                " WHERE status='active' AND invalid_at IS NULL AND owner=?",
                (owner,),
            ).fetchone()[0])
        finally:
            c.close()

    # ─────────────────────────────── 列表 / 详情
    def list_by(self, owner: str = "", phase: str = "", limit: int = 10,
                kind: str = "", tag: str = "") -> List[Dict[str, Any]]:
        sql = ("SELECT * FROM memories WHERE status='active'"
               " AND invalid_at IS NULL AND owner=? AND hidden=0")
        args: List[Any] = [owner]
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        if tag:
            sql += " AND instr(',' || tags || ',', ?)>0"
            args.append("," + tag + ",")
        sql += " ORDER BY pinned DESC, importance DESC, created_at DESC LIMIT ?"
        args.append(max(1, min(limit, 50)))
        c = self._conn()
        try:
            rows = c.execute(sql, args).fetchall()
        finally:
            c.close()
        out = []
        for r in rows:
            d = dict(r)
            d["_phase"] = phase_of(float(d["importance"] or 0.5))
            d.pop("embedding", None)
            if phase and d["_phase"] != phase:
                continue
            out.append(d)
        return out

    def get(self, mid: int) -> Optional[Dict[str, Any]]:
        c = self._conn()
        try:
            r = c.execute(
                "SELECT * FROM memories WHERE id=? AND status='active'", (mid,)
            ).fetchone()
        finally:
            c.close()
        if not r:
            return None
        d = dict(r)
        d["_phase"] = phase_of(float(d["importance"] or 0.5))
        d.pop("embedding", None)
        return d

    def stats(self, owner: str = "") -> Dict[str, Any]:
        c = self._conn()
        try:
            total = c.execute(
                "SELECT COUNT(*) FROM memories"
                " WHERE status='active' AND invalid_at IS NULL AND owner=?", (owner,)
            ).fetchone()[0]
            rows = c.execute(
                "SELECT importance FROM memories"
                " WHERE status='active' AND invalid_at IS NULL AND owner=?", (owner,)
            ).fetchall()
        finally:
            c.close()
        by_phase: Dict[str, int] = {}
        for r in rows:
            ph = phase_of(float(r["importance"] or 0.5))
            by_phase[ph] = by_phase.get(ph, 0) + 1
        return {"total": total, "by_phase": by_phase}

    # ─────────────────────────────── 情绪
    def supersede(self, old_id: int, new_id: int, owner: str = "") -> bool:
        """旧说法标记失效（不删除），指向新说法。借鉴 Graphiti 双时态思路。"""
        c = self._conn()
        try:
            cur = c.execute(
                "UPDATE memories SET invalid_at=?, superseded_by=?"
                " WHERE id=? AND owner=? AND status='active' AND invalid_at IS NULL"
                " AND locked=0", (time.time(), new_id, old_id, owner),
            )
            c.commit()
            return cur.rowcount > 0
        finally:
            c.close()

    def history(self, mid: int) -> List[Dict[str, Any]]:
        """沿 superseded_by 链回溯被取代的旧说法（新→旧）。"""
        out: List[Dict[str, Any]] = []
        seen = set()
        cur_id = mid
        c = self._conn()
        try:
            o_ = c.execute("SELECT owner FROM memories WHERE id=?", (mid,)).fetchone()
            if not o_:
                return out
            while True:
                r = c.execute(
                    "SELECT * FROM memories WHERE superseded_by=? AND status='active' AND owner=?",
                    (cur_id, o_[0]),
                ).fetchone()
                if not r or r["id"] in seen:
                    break
                d = dict(r)
                d.pop("embedding", None)
                d["_phase"] = phase_of(float(d["importance"] or 0.5))
                out.append(d)
                seen.add(r["id"])
                cur_id = r["id"]
        finally:
            c.close()
        return out

    def revisions(self, mid: int) -> List[Dict[str, Any]]:
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT * FROM revisions WHERE memory_id=? ORDER BY ts DESC", (mid,)
            ).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    # ══════════════════════════════════════════════ v3.3 回收站
    def restore(self, mid: int, owner: str = "") -> bool:
        c = self._conn()
        try:
            cur = c.execute(
                "UPDATE memories SET status='active'"
                " WHERE id=? AND owner=? AND status IN ('deleted', 'mistaken')",
                (mid, owner),
            )
            c.commit()
            return cur.rowcount > 0
        finally:
            c.close()

    def trash(self, owner: str = "", limit: int = 20) -> List[Dict[str, Any]]:
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT id, text, kind, importance, created_at FROM memories"
                " WHERE status='deleted' AND owner=? ORDER BY id DESC LIMIT ?",
                (owner, max(1, min(limit, 50))),
            ).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    # ══════════════════════════════════════════════ v3.3 标签 / 置顶 / 收藏
    def _set_flag(self, mid: int, owner: str, col: str, val) -> bool:
        c = self._conn()
        try:
            cur = c.execute(
                f"UPDATE memories SET {col}=?"
                " WHERE id=? AND owner=? AND status='active'",
                (val, mid, owner),
            )
            c.commit()
            return cur.rowcount > 0
        finally:
            c.close()

    def set_tags(self, mid: int, owner: str, tags: str) -> bool:
        tags = ",".join(t.strip() for t in (tags or "").split(",") if t.strip())
        return self._set_flag(mid, owner, "tags", tags)

    def set_hooks(self, mid: int, words, owner: str = "", append: bool = False) -> bool:
        """v5.9.1 钩子词：他以后可能怎么说这件事（「在减肥」→ 体重、瘦了、轻了）。检索时这句里整个出现就想起。
        words：列表或「、，,」隔开的字符串；每个 1~12 字，最多 8 个。append=True 时并到原有的后面。"""
        if isinstance(words, str):
            words = re.split(r"[、，,;；/\s]+", words)
        ws: List[str] = []
        if append:
            cur = self.get(int(mid)) or {}
            ws = [w for w in str(cur.get("hooks") or "").split(",") if w]
        for w in words or []:
            w = norm_text(str(w)).strip()
            if 1 <= len(w) <= 12 and w not in ws and not looks_like_instruction(w):
                ws.append(w)
        return self._set_flag(mid, owner, "hooks", ",".join(ws[:8]))

    def set_pinned(self, mid: int, owner: str, on: bool) -> bool:
        return self._set_flag(mid, owner, "pinned", 1 if on else 0)

    def set_favorite(self, mid: int, owner: str, on: bool) -> bool:
        return self._set_flag(mid, owner, "favorite", 1 if on else 0)

    def taboos(self, owner: str = "", limit: int = 3) -> List[Dict[str, Any]]:
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT id, text, importance FROM memories"
                " WHERE status='active' AND invalid_at IS NULL AND owner=? AND kind='taboo'"
                " ORDER BY importance DESC, created_at DESC LIMIT ?",
                (owner, max(1, min(limit, 10))),
            ).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    def pinned(self, owner: str = "", limit: int = 2) -> List[Dict[str, Any]]:
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT id, text, kind, importance FROM memories"
                " WHERE status='active' AND invalid_at IS NULL AND owner=? AND pinned=1 AND hidden=0"
                " ORDER BY importance DESC LIMIT ?",
                (owner, max(1, min(limit, 10))),
            ).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    # ══════════════════════════════════════════════ v3.4
    def state_get(self, key: str, default: str = "") -> str:
        c = self._conn()
        try:
            r = c.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        finally:
            c.close()
        return r[0] if r and r[0] is not None else default

    def state_set(self, key: str, value: str) -> None:
        c = self._conn()
        try:
            c.execute("INSERT OR REPLACE INTO state(key, value) VALUES(?, ?)", (key, str(value)))
            c.commit()
        finally:
            c.close()

    def search_time(self, owner: str, start: float, end: float,
                    keyword: str = "", limit: int = 20) -> List[Dict[str, Any]]:
        sql = ("SELECT id, text, kind, importance, created_at FROM memories"
               " WHERE status='active' AND invalid_at IS NULL AND owner=?"
               " AND created_at>=? AND created_at<? AND hidden=0")
        args: List[Any] = [owner, start, end]
        if keyword:
            sql += " AND instr(lower(text), ?)>0"
            args.append(keyword.lower())
        sql += " ORDER BY created_at DESC LIMIT ?"
        args.append(max(1, min(limit, 50)))
        c = self._conn()
        try:
            rows = c.execute(sql, args).fetchall()
        finally:
            c.close()
        out = []
        for r in rows:
            d = dict(r)
            d["_phase"] = phase_of(float(d["importance"] or 0.5))
            out.append(d)
        return out

    # ══════════════════════════════════════════════ v3.3 导出 / 导入
