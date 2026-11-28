"""记忆库的其余部分（MemoryStore 的三个 mixin）：心情流水和约定、实体关系和自动整理、管理 / 体检 / 备份 / 导入导出 / 报表。

v5.5 由这些文件合成（按顺序）：store_care.py、store_graph.py、store_admin.py
"""

from __future__ import annotations

import array
import json
import math
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from .textutil import (EMOTIONS, _DAY, _today0, mask_private, safe_text,
                           looks_like_instruction, text_similarity, content_grams, coverage,
                           negation_core, normalize, pack_vec, phase_of, unpack_vec, guess_kind)
except ImportError:  # pragma: no cover
    from textutil import (EMOTIONS, _DAY, _today0, mask_private, safe_text, looks_like_instruction,
                          text_similarity, content_grams, coverage, negation_core, normalize,
                          pack_vec, phase_of, unpack_vec, guess_kind)  # type: ignore


# ══════════════════════════════════════════════════════════════ 记忆存储 · 陪伴：心情流水、约定、称呼、顺带想起。（v5.4 及以前是 store_care.py）
#
# 由 store.MemoryStore 继承使用；所有方法都只通过 self._conn() 拿连接。

_EVENTISH = re.compile(r"失眠|生病|发烧|感冒|头疼|头痛|住院|手术|体检|复查|考试|考研|面试|成绩|上岸|录取|出差|旅行|旅游|搬家|"
                       r"结婚|分手|离职|辞职|升职|加薪|跳槽|吵架|和好|去世|加班|被骂|挨批|难过|伤心|紧张|焦虑|累|"
                       r"不舒服|受伤|丢了|迟到|比赛|演出|答辩|见家长|相亲|约会|生日|聚会")


def _ent_name(name: str) -> str:
    """v5.9：人和物的名字去掉整个包着的书名号 / 引号——自动从「《三体》」里认出的作品记成「三体」，
    模型整理时写的「《三体》」以前会另起一个点，图谱里同一本书出现两次。"""
    n = (name or "").strip()
    while len(n) >= 3 and n[0] + n[-1] in ("《》", "「」", "『』", "“”", '""', "''", "【】", "〈〉"):
        n = n[1:-1].strip()
    return n


class CareMixin:
    def mood_add(self, emotion: str, owner: str = "", intensity: float = 0.6,
                 memory_id: Optional[int] = None, trigger: str = "") -> int:
        v, a = EMOTIONS.get(emotion, EMOTIONS["中性"])
        c = self._conn()
        try:
            cur = c.execute(
                "INSERT INTO emotions (owner, ts, emotion, valence, arousal, intensity, memory_id, trigger)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (owner, time.time(), emotion, v, a,
                 max(0.0, min(1.0, intensity)), memory_id, trigger),
            )
            c.commit()
            return int(cur.lastrowid or 0)
        finally:
            c.close()

    def mood_current(self, owner: str = "", half_life_hours: float = 6.0) -> Dict[str, Any]:
        """当前心情：最近的情绪按时间指数加权，越久越淡，最终回中性。"""
        now = time.time()
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT * FROM emotions WHERE owner=? ORDER BY ts DESC LIMIT 50", (owner,)
            ).fetchall()
        finally:
            c.close()
        if not rows:
            return {"emotion": "中性", "valence": 0.0, "arousal": 0.2,
                    "intensity": 0.0, "samples": 0}
        wsum = 0.0
        vs = 0.0
        as_ = 0.0
        best = rows[0]
        best_w = -1.0
        hl = max(0.5, half_life_hours) * 3600
        for r in rows:
            age = max(0.0, now - float(r["ts"] or now))
            w = (0.5 ** (age / hl)) * float(r["intensity"] or 0.6)
            if w < 1e-3:
                continue
            wsum += w
            vs += float(r["valence"]) * w
            as_ += float(r["arousal"]) * w
            if w > best_w:
                best_w = w
                best = r
        if wsum <= 0:
            return {"emotion": "中性", "valence": 0.0, "arousal": 0.2,
                    "intensity": 0.0, "samples": len(rows)}
        v = vs / wsum
        a = as_ / wsum
        return {
            "emotion": best["emotion"],
            "valence": round(v, 3),
            "arousal": round(a, 3),
            # 强度取加权平均，不再乘 2（原来只有一条时会顶到 1.00）
            "intensity": round(min(1.0, wsum / max(1.0, float(len(rows)))), 3),
            "samples": len(rows),
            "since": best["ts"],
        }

    def mood_of_memory(self, memory_id: int) -> List[Dict[str, Any]]:
        """某条记忆当时的情绪（关联到这件事的心情）。"""
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT * FROM emotions WHERE memory_id=? ORDER BY ts ASC", (memory_id,)
            ).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    def mood_timeline(self, owner: str = "", limit: int = 10) -> List[Dict[str, Any]]:
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT * FROM emotions WHERE owner=? ORDER BY ts DESC LIMIT ?",
                (owner, max(1, min(limit, 50))),
            ).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    # ══════════════════════════════════════════════ v3.3 事实有效期
    def mood_calendar(self, owner: str = "", days: int = 30,
                      now: Optional[float] = None) -> List[Tuple[str, Optional[float], str]]:
        now = now if now is not None else time.time()
        start = _today0(now) - (days - 1) * _DAY
        c = self._conn()
        try:
            rows = c.execute("SELECT ts, emotion, valence FROM emotions WHERE owner=? AND ts>=?",
                             (owner, start)).fetchall()
        finally:
            c.close()
        buckets: Dict[int, List] = {}
        for r in rows:
            buckets.setdefault(int((r["ts"] - start) // _DAY), []).append(r)
        out = []
        for i in range(days):
            day = time.strftime("%m-%d", time.localtime(start + i * _DAY + 3600))
            b = buckets.get(i)
            if not b:
                out.append((day, None, ""))
                continue
            v = sum(float(x["valence"]) for x in b) / len(b)
            cnt: Dict[str, int] = {}
            for x in b:
                cnt[x["emotion"]] = cnt.get(x["emotion"], 0) + 1
            out.append((day, v, max(cnt, key=cnt.get)))
        return out

    def promise_add(self, text: str, owner: str = "",
                    due_at: Optional[float] = None) -> int:
        text = (text or "").strip()
        if not text:
            return 0
        c = self._conn()
        try:
            cur = c.execute(
                "INSERT INTO promises (owner, text, created_at, due_at)"
                " VALUES (?,?,?,?)", (owner, text, time.time(), due_at),
            )
            c.commit()
            return int(cur.lastrowid or 0)
        finally:
            c.close()

    def promise_list(self, owner: str = "", status: str = "open",
                     limit: int = 20) -> List[Dict[str, Any]]:
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT * FROM promises WHERE owner=? AND status=?"
                " ORDER BY due_at IS NULL, due_at ASC, id DESC LIMIT ?",
                (owner, status, max(1, min(limit, 50))),
            ).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    def promise_done(self, pid: int, owner: str = "") -> bool:
        c = self._conn()
        try:
            cur = c.execute(
                "UPDATE promises SET status='done', done_at=?"
                " WHERE id=? AND owner=? AND status='open'",
                (time.time(), pid, owner),
            )
            c.commit()
            return cur.rowcount > 0
        finally:
            c.close()

    def promises_due(self, owner: str = "", now: Optional[float] = None,
                     horizon: float = 86400) -> List[Dict[str, Any]]:
        """open 且 24 小时内到期（含逾期）的约定，最早到期在前。"""
        now = now if now is not None else time.time()
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT * FROM promises WHERE owner=? AND status='open'"
                " AND due_at IS NOT NULL AND due_at<=? ORDER BY due_at ASC",
                (owner, now + horizon),
            ).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    # ══════════════════════════════════════════════ v3.3 别名
    def addresses(self, owner: str = "", limit: int = 2) -> List[Dict[str, Any]]:
        c = self._conn()
        try:
            rows = c.execute("SELECT id, text FROM memories WHERE owner=? AND status='active'"
                             " AND invalid_at IS NULL AND hidden=0 AND kind IN ('address','catchphrase')"
                             " ORDER BY kind, weight DESC LIMIT ?", (owner, limit)).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    # ══════════════════════════════════════════════ v5.8 「关于他」常驻块
    # 参考 Letta 的 human 记忆块（关于对方的要点，每轮都在、不用检索）和 Memobase 的「用户画像 + 最近事件」：
    # 以前只有问到才想起，闲聊（「早上好」「在干嘛」）时她对他一无所知。这里不看这句话说什么，挑最要紧的几条一直带着。
    _CONF_W = {"亲口": 1.0, None: 0.9, "": 0.9, "归纳": 0.85, "转述": 0.75, "推测": 0.7}

    def about_pack(self, owner: str = "", now: Optional[float] = None, facts: int = 5,
                   event_days: float = 3.0, events: int = 2, max_chars: int = 40) -> Dict[str, Any]:
        """{"facts": [...], "events": [...], "insight": {...} 或 None}。每条 {id, text, kind, ...}。只读。

        facts：事实 / 偏好 / 习惯 / 底线，按 本身多重要 × 可信度 + 被想起的次数 排，意思重复的只留一条；置顶的不算（另有地方放）
        events：最近 event_days 天里他身上发生的事（经历，本身重要度 ≥ 0.45），新的在前
        insight：最近 30 天里最新的一条体会（每日反思归纳的）"""
        now = now if now is not None else time.time()
        out: Dict[str, Any] = {"facts": [], "events": [], "insight": None}
        if not owner and owner != "":
            return out
        base = ("FROM memories WHERE owner=? AND status='active' AND invalid_at IS NULL AND hidden=0"
                " AND (expires_at IS NULL OR expires_at>?) AND rolled_into IS NULL")
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT id, text, kind, weight, importance, access_count, confidence, created_at, pinned " + base +
                " AND kind IN ('semantic','preference','habit','core') AND pinned=0"
                " ORDER BY weight DESC, access_count DESC, created_at DESC LIMIT 60", (owner, now)).fetchall()
            ev = c.execute(
                "SELECT id, text, kind, weight, created_at " + base +
                " AND kind='episodic' AND created_at>=? AND COALESCE(weight, importance)>=0.45"
                " ORDER BY created_at DESC LIMIT 12", (owner, now, now - event_days * _DAY)).fetchall()
            ins = c.execute(
                "SELECT id, text, created_at " + base + " AND kind='reflection' AND created_at>=?"
                " ORDER BY created_at DESC LIMIT 1", (owner, now, now - 30 * _DAY)).fetchone()
        finally:
            c.close()

        def score(r) -> float:
            w = r["weight"] if r["weight"] is not None else (r["importance"] or 0.5)
            s = float(w) * self._CONF_W.get(r["confidence"], 0.9)
            s += min(int(r["access_count"] or 0), 10) * 0.012
            if r["kind"] == "core":
                s += 0.08
            return s

        picked: List[Dict[str, Any]] = []
        for r in sorted(rows, key=score, reverse=True):
            t = (r["text"] or "").strip()
            if not t or looks_like_instruction(t):
                continue
            if any(text_similarity(t, p["text"]) >= 0.6 for p in picked):
                continue
            picked.append({"id": r["id"], "text": t[:max_chars], "kind": r["kind"], "score": round(score(r), 3)})
            if len(picked) >= facts:
                break
        out["facts"] = picked
        evs: List[Dict[str, Any]] = []
        # 像「发生了什么」的（面试、生病、吵架、搬家、考试……）排前面；只是在陈述事实的往后
        ev = sorted(ev, key=lambda r: (not _EVENTISH.search(r["text"] or ""), -float(r["created_at"] or 0)))
        for r in ev:
            t = (r["text"] or "").strip()
            if not t or looks_like_instruction(t) or any(text_similarity(t, p["text"]) >= 0.6 for p in evs + picked):
                continue
            evs.append({"id": r["id"], "text": t[:max_chars], "kind": "episodic", "created_at": r["created_at"]})
            if len(evs) >= events:
                break
        out["events"] = evs
        if ins and (ins["text"] or "").strip() and not looks_like_instruction(ins["text"]):
            out["insight"] = {"id": ins["id"], "text": ins["text"].strip()[:max_chars + 10], "kind": "reflection"}
        return out

    # ══════════════════════════════════════════════ v3.3 承诺追踪
    def dormant_pick(self, owner: str = "", seed: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """挑一条「快忘了但值得想起」的：本身重要或带情绪或收藏过，但很久没被想起。"""
        now = time.time()
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT id, text, weight, importance, favorite, valence, last_access_at, created_at"
                " FROM memories WHERE owner=? AND status='active' AND invalid_at IS NULL"
                " AND hidden=0 AND kind NOT IN ('taboo','core') AND created_at<?"
                " AND COALESCE(last_access_at, created_at)<? ORDER BY importance ASC LIMIT 80",
                (owner, now - 3 * 86400, now - 7 * 86400)).fetchall()
        finally:
            c.close()
        best, bs = None, 0.0
        for r in rows:
            sc = (float(r["weight"] or r["importance"] or 0.5) + 0.3 * (r["favorite"] or 0)
                  + 0.2 * abs(float(r["valence"] or 0)) + (0.0 if seed is None else ((r["id"] * 2654435761 + seed) % 97) / 400.0))
            if sc > bs:
                best, bs = dict(r), sc
        return best if best and bs >= 0.5 else None


# ══════════════════════════════════════════════════════════════ 记忆存储 · 图谱与整理：实体、关系、别名、同义词、自动整理落库、反思、人物/年表/关系邻居。（v5.4 及以前是 store_graph.py）
#
# 由 store.MemoryStore 继承使用；所有方法都只通过 self._conn() 拿连接。

class GraphMixin:
    def entity_upsert(self, name: str, owner: str = "", etype: str = "") -> int:
        name = _ent_name(name)
        if len(name) < 2:
            return 0
        c = self._conn()
        try:
            canon = c.execute("SELECT canonical FROM aliases WHERE owner=? AND alias=?",
                              (owner, name)).fetchone()
            if canon:
                name = canon[0]
            r = c.execute("SELECT id FROM entities WHERE owner=? AND name=?", (owner, name)).fetchone()
            if r:
                if etype:
                    c.execute("UPDATE entities SET etype=? WHERE id=? AND etype=''", (etype, r[0]))
                    c.commit()
                return int(r[0])
            cur = c.execute("INSERT INTO entities (owner, name, etype, created_at) VALUES (?,?,?,?)",
                            (owner, name, etype, time.time()))
            eid = int(cur.lastrowid or 0)
            # 新实体：把库里已经提到它的记忆补挂上
            for (mid,) in c.execute("SELECT id FROM memories WHERE owner=? AND status='active'"
                                    " AND instr(text, ?)>0", (owner, name)).fetchall():
                c.execute("INSERT OR IGNORE INTO memory_entities VALUES (?, ?)", (mid, eid))
            c.commit()
            return eid
        finally:
            c.close()

    def link(self, mid: int, names: List[str], owner: str = "") -> int:
        n = 0
        for nm in names or []:
            eid = self.entity_upsert(nm, owner)
            if eid:
                c = self._conn()
                try:
                    c.execute("INSERT OR IGNORE INTO memory_entities VALUES (?, ?)", (mid, eid))
                    c.commit()
                    n += 1
                finally:
                    c.close()
        return n

    def relation_add(self, src: str, rel: str, dst: str, owner: str = "",
                     memory_id: Optional[int] = None, single: bool = False,
                     at: Optional[float] = None) -> int:
        """加一条关系。single=True 表示这个关系只能有一个值（住在/在…工作/养的猫叫），
        同主语同关系的旧边自动失效（不删，可回溯）——Graphiti 的边失效思路。
        at（v5.15.1.3）：这条关系从什么时候起成立，补图谱时传那条记忆记下的时间；不传 = 现在。
        单值关系按成立时间比先后（Graphiti 也是按 valid_at 比，不按写进库的先后）：
        已经有比它新的说法，它就只当「以前的事」记着，不去作废新的——补旧记忆不会把「住上海」改回「住杭州」。"""
        src, rel, dst = _ent_name(src), (rel or "").strip(), _ent_name(dst)
        if not (src and rel and dst):
            return 0
        self.entity_upsert(src, owner)
        self.entity_upsert(dst, owner)
        src = self.alias_expand(src, owner) if len(src) >= 1 else src
        dst = self.alias_expand(dst, owner) if len(dst) >= 1 else dst
        now = time.time()
        try:
            t0 = float(at) if at else now
        except (TypeError, ValueError):
            t0 = now
        c = self._conn()
        try:
            same = c.execute("SELECT id FROM relations WHERE owner=? AND src=? AND rel=? AND dst=?"
                             " AND invalid_at IS NULL", (owner, src, rel, dst)).fetchone()
            if same:
                return int(same[0])
            inv = None
            if single:
                newer = c.execute("SELECT MIN(valid_at) FROM relations WHERE owner=? AND src=? AND rel=?"
                                  " AND invalid_at IS NULL AND valid_at>?", (owner, src, rel, t0)).fetchone()
                if newer and newer[0] is not None:
                    inv = float(newer[0])          # 后来有了新说法：这条只当以前的事
                else:
                    c.execute("UPDATE relations SET invalid_at=? WHERE owner=? AND src=? AND rel=?"
                              " AND invalid_at IS NULL", (t0, owner, src, rel))
            cur = c.execute("INSERT INTO relations (owner, src, rel, dst, memory_id, valid_at,"
                            " invalid_at, created_at) VALUES (?,?,?,?,?,?,?,?)",
                            (owner, src, rel, dst, memory_id, t0, inv, now))
            c.commit()
            return int(cur.lastrowid or 0)
        finally:
            c.close()


    # ══════════════════════════════════════════════ v5.16 实时脑图
    # 轨迹（她用到了哪块）不进库，只在插件内存里留最近一小时（main._trace / brain_since），这里只管光点和按编号取原文。

    def brain_points(self, owner: str, limit: int = 600) -> List[Dict[str, Any]]:
        """脑图上的光点：每条在用的记忆、没兑现的约定、提得最多的人和物。越重要越亮。"""
        out: List[Dict[str, Any]] = []
        c = self._conn()
        try:
            for r in c.execute("SELECT id, text, kind, COALESCE(weight, importance) w, importance s, created_at,"
                               " last_access_at, confidence FROM memories WHERE owner=? AND status='active'"
                               " AND invalid_at IS NULL AND hidden=0 ORDER BY pinned DESC, COALESCE(weight, importance) DESC,"
                               " created_at DESC LIMIT ?", (owner, max(1, int(limit)))).fetchall():
                out.append({"k": f"m{r['id']}", "kind": r["kind"] or "", "w": round(float(r["w"] or 0.5), 2),
                            "s": round(float(r["s"] or 0.5), 2), "at": float(r["created_at"] or 0),
                            "use": float(r["last_access_at"] or 0), "t": str(r["text"] or "")[:48]})
            for r in c.execute("SELECT id, text, due_at, created_at FROM promises WHERE owner=? AND status='open'"
                               " ORDER BY created_at DESC LIMIT 40", (owner,)).fetchall():
                out.append({"k": f"p{r['id']}", "kind": "promise", "w": 0.6, "s": 0.7,
                            "at": float(r["created_at"] or 0), "use": 0.0, "t": str(r["text"] or "")[:48]})
            for r in c.execute("SELECT e.id, e.name, COUNT(me.memory_id) n, e.created_at FROM entities e"
                               " LEFT JOIN memory_entities me ON me.entity_id=e.id WHERE e.owner=? GROUP BY e.id"
                               " ORDER BY n DESC LIMIT 60", (owner,)).fetchall():
                out.append({"k": f"e{r['id']}", "kind": "entity", "w": round(min(0.8, 0.3 + 0.06 * int(r["n"] or 0)), 2),
                            "s": 0.6, "at": float(r["created_at"] or 0), "use": 0.0, "t": str(r["name"] or "")[:20]})
        finally:
            c.close()
        return out

    def brain_texts(self, owner: str, refs: List[str]) -> Dict[str, Optional[str]]:
        """按编号现取原文（回放时也一样）；删了的、不是这个人的给 None（页面写「已删除」）。只认 m / p / e。"""
        want: Dict[str, List[int]] = {"m": [], "p": [], "e": []}
        for r in refs or []:
            r = str(r)
            if len(r) > 1 and r[0] in want and r[1:].isdigit():
                want[r[0]].append(int(r[1:]))
        out: Dict[str, Optional[str]] = {}
        c = self._conn()
        try:
            for k, table, col, extra in (("m", "memories", "text", " AND status='active'"),
                                         ("p", "promises", "text", ""), ("e", "entities", "name", "")):
                ids = list(dict.fromkeys(want[k]))[:200]
                if not ids:
                    continue
                got = {int(r[0]): str(r[1] or "") for r in c.execute(
                    f"SELECT id, {col} FROM {table} WHERE owner=? AND id IN (%s)" % ",".join("?" * len(ids)) + extra,
                    [owner] + ids).fetchall()}
                for i in ids:
                    out[f"{k}{i}"] = got.get(i)
        finally:
            c.close()
        return out

    # ══════════════════════════════════════════════ v5.15.1.3 补图谱
    _GRAPH_WHERE = (" FROM memories m WHERE m.owner=? AND m.status='active' AND m.invalid_at IS NULL"
                    " AND m.hidden=0 AND m.kind<>'reflection'"
                    " AND NOT EXISTS (SELECT 1 FROM relations r WHERE r.memory_id=m.id)")
    _GRAPH_UNSEEN = " AND NOT EXISTS (SELECT 1 FROM graph_scan g WHERE g.memory_id=m.id)"

    def memories_without_rel(self, owner: str = "", limit: int = 10) -> List[Dict[str, Any]]:
        """还没进图谱的记忆：在用、没失效、没隐藏、不是归纳出的体会，relations 里没有一条挂着它，
        补图谱也还没看过它（看过、里面本来就没有关系的——「他今天很累」——不再反复送去模型）。
        从旧到新给：单值关系（住在…）按先后写，后来的说法自然盖过以前的。
        返回 [{id, text, kind, at}]，at = 这件事记下的时间（写关系时当成立时间）。"""
        c = self._conn()
        try:
            rows = c.execute("SELECT m.id, m.text, m.kind, COALESCE(m.valid_at, m.created_at) AS at"
                             + self._GRAPH_WHERE + self._GRAPH_UNSEEN +
                             " ORDER BY at ASC, m.id ASC LIMIT ?", (owner, max(1, int(limit)))).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    def graph_backlog(self, owner: str = "") -> Dict[str, int]:
        """补图谱前报数：left = 还要送的；seen = 看过但里面没有关系的；linked = 已经挂着关系的。"""
        c = self._conn()
        try:
            left = int(c.execute("SELECT COUNT(*)" + self._GRAPH_WHERE + self._GRAPH_UNSEEN,
                                 (owner,)).fetchone()[0])
            nolink = int(c.execute("SELECT COUNT(*)" + self._GRAPH_WHERE, (owner,)).fetchone()[0])
            total = int(c.execute("SELECT COUNT(*) FROM memories m WHERE m.owner=? AND m.status='active'"
                                  " AND m.invalid_at IS NULL AND m.hidden=0 AND m.kind<>'reflection'",
                                  (owner,)).fetchone()[0])
        finally:
            c.close()
        return {"left": left, "seen": nolink - left, "linked": total - nolink, "total": total}

    def graph_mark_seen(self, ids: List[int], owner: str = "") -> int:
        """这几条补图谱看过了（不管抽没抽出关系）。"""
        ids = [int(i) for i in ids or []]
        if not ids:
            return 0
        now = time.time()
        c = self._conn()
        try:
            c.executemany("INSERT OR REPLACE INTO graph_scan (memory_id, owner, ts) VALUES (?,?,?)",
                          [(i, owner, now) for i in ids])
            c.commit()
        finally:
            c.close()
        return len(ids)

    def graph_rescan(self, owner: str = "") -> int:
        """换了后台模型、想让「看过但没抽出关系的」再送一遍：清掉看过的标记。已经写进去的关系不动。"""
        c = self._conn()
        try:
            n = c.execute("DELETE FROM graph_scan WHERE owner=? AND memory_id NOT IN"
                          " (SELECT memory_id FROM relations WHERE memory_id IS NOT NULL)", (owner,)).rowcount
            c.commit()
        finally:
            c.close()
        return int(n or 0)

    def relations_of(self, name: str, owner: str = "", include_past: bool = True,
                     limit: int = 20) -> List[Dict[str, Any]]:
        name = self.alias_expand((name or "").strip(), owner)
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT src, rel, dst, valid_at, invalid_at, memory_id FROM relations"
                " WHERE owner=? AND (src=? OR dst=?)"
                + ("" if include_past else " AND invalid_at IS NULL") +
                " ORDER BY invalid_at IS NOT NULL, valid_at DESC LIMIT ?",
                (owner, name, name, limit)).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    def entity_list(self, owner: str = "", limit: int = 30) -> List[Dict[str, Any]]:
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT e.name, e.etype, COUNT(me.memory_id) n FROM entities e LEFT JOIN"
                " memory_entities me ON me.entity_id=e.id WHERE e.owner=? GROUP BY e.id"
                " ORDER BY n DESC LIMIT ?", (owner, limit)).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    def context_pack(self, text: str, owner: str = "", limit: int = 12) -> List[Dict[str, Any]]:
        """给自动提取用：跟这段对话相关的已有记忆（让模型判断新增/更新/删除）。"""
        return self.search(text, owner, limit, include_hidden=True)

    # ══════════════════════════════════════════════ v4.0 自动提取落库（Mem0 ADD/UPDATE/DELETE）
    def apply_ops(self, ops: List[Dict[str, Any]], owner: str = "",
                  embed=None, emb_model: str = "",
                  quotes: Optional[List[str]] = None, rels: bool = True) -> Dict[str, int]:
        """ops: [{op, id?, text, kind, weight, entities[], relations[[s,r,o,single]]}]
        rels（v5.15.1.3）：False = 关系不写（长图谱 graph_extract 关着）。
        embed: 可选的 text -> vector 函数。锁住/隐藏的记忆不会被改。
        quotes（v5.1）：对方这几轮的原话。每条新记忆挂上最像的那句当出处，回溯、纠错都靠它。"""
        cnt = {"add": 0, "update": 0, "delete": 0, "skip": 0, "merge": 0}
        # v5.15 记下这一次整理改了哪些，/记忆 撤销整理 能退回去（SillyTavern / RisuAI 的摘要可以回滚）
        self.last_journal = {"added": [], "updated": [], "deleted": []}
        allowed = {"episodic", "semantic", "preference", "taboo", "core", "address", "habit",
                   "catchphrase"}
        for op in ops or []:
            try:
                kind_op = str(op.get("op") or "ADD").upper()
                text = safe_text(mask_private(str(op.get("text") or "").strip()))[:200]
                if text and looks_like_instruction(text):
                    cnt["skip"] += 1     # v4.5：对话里的提示词注入不进长期记忆
                    continue
                kind = op.get("kind") if op.get("kind") in allowed else "semantic"
                w = op.get("weight")
                try:
                    w = max(0.1, min(0.8, float(w))) if w is not None else None
                except (TypeError, ValueError):
                    w = None
                target = None
                if op.get("id") is not None:
                    try:
                        target = self.get(int(op["id"]))
                    except (TypeError, ValueError):
                        target = None
                    if target and (target["owner"] != owner or target.get("locked")
                                   or target.get("hidden")):
                        target = None
                mid = 0
                if kind_op == "ADD" and text:
                    vec = embed(text) if embed else None
                    imp = w if w is not None else (0.75 if kind in ("taboo", "core") else
                                                   0.6 if kind in ("preference", "address") else 0.5)
                    mid, merged = self.add_ex(text, owner, kind, imp, embedding=vec,
                                              embedding_model=emb_model if vec else "", source="extract")
                    if mid and merged:
                        cnt["merge"] += 1          # v5.1：意思一样的并进旧的那条，不另起一条
                    elif mid:
                        self.set_confidence(mid, owner, "提取")
                        self._attach_quote(mid, owner, text, quotes)
                        cnt["add"] += 1
                        self.last_journal["added"].append(int(mid))
                elif kind_op == "UPDATE" and target and text and text != target["text"]:
                    # 新说法另起一条，旧的标记失效 → 能回溯（比原地改更可靠）
                    vec = embed(text) if embed else None
                    mid, merged_ = self.add_ex(text, owner, target["kind"], float(target["importance"]),
                                               embedding=vec, embedding_model=emb_model if vec else "",
                                               source="extract")
                    if mid and mid != target["id"] and self.supersede(target["id"], mid, owner):
                        cnt["update"] += 1
                        if merged_:
                            # v5.17.2.4 新说法跟另一条已有的一样，并进了那条：撤销时只恢复旧说法，别把那条原有的删掉，
                            # 它本来的可信度和出处也不动
                            self.last_journal["updated"].append([int(target["id"]), int(mid), "merged"])
                        else:
                            self.set_confidence(mid, owner, "提取")
                            self._attach_quote(mid, owner, text, quotes)
                            self.last_journal["updated"].append([int(target["id"]), int(mid)])
                elif kind_op == "DELETE" and target:
                    c = self._conn()
                    try:
                        # v5.17.2.4 已经失效的（被取代了）不再作废：撤销时会把它清回有效，新旧两种说法同时在
                        cur = c.execute("UPDATE memories SET invalid_at=? WHERE id=? AND locked=0 AND invalid_at IS NULL",
                                        (time.time(), target["id"]))
                        c.commit()
                        ok_ = cur.rowcount > 0
                    finally:
                        c.close()
                    if ok_:
                        cnt["delete"] += 1
                        self.last_journal["deleted"].append(int(target["id"]))
                    else:
                        cnt["skip"] += 1
                else:
                    cnt["skip"] += 1
                if mid:
                    self.link(mid, [str(x) for x in (op.get("entities") or [])][:6], owner)
                    if op.get("hooks") and hasattr(self, "set_hooks"):
                        # v5.9.1：只留这条记忆里没有的说法（有的本来就能对上）
                        tn = (text or "").lower()
                        hk = [h for h in op["hooks"] if str(h).strip() and str(h).strip().lower() not in tn]
                        if hk:
                            self.set_hooks(mid, hk, owner, append=True)
                    for rl in ((op.get("relations") or [])[:4] if rels else []):
                        if isinstance(rl, (list, tuple)) and len(rl) >= 3:
                            self.relation_add(str(rl[0]), str(rl[1]), str(rl[2]), owner, mid,
                                              bool(rl[3]) if len(rl) > 3 else False)
            except Exception:
                cnt["skip"] += 1
        return cnt

    def undo_extract(self, owner: str, j: Dict[str, Any]) -> Dict[str, int]:
        """v5.15 撤销一次自动整理：新记的软删（进回收站，/记忆 回收站 还能找回来），
        改过的把旧说法恢复、新说法软删，作废的恢复，约定和纪念日由调用方处理。锁住的不动。"""
        out = {"added": 0, "updated": 0, "deleted": 0}
        c = self._conn()
        try:
            for mid in j.get("added") or []:
                cur = c.execute("UPDATE memories SET status='deleted' WHERE id=? AND owner=? AND status='active'"
                                " AND locked=0", (int(mid), owner))
                out["added"] += cur.rowcount
            for pair in j.get("updated") or []:
                old, new = pair[0], pair[1]
                if not (len(pair) > 2 and pair[2] == "merged"):
                    c.execute("UPDATE memories SET status='deleted' WHERE id=? AND owner=? AND status='active'"
                              " AND locked=0", (int(new), owner))
                cur = c.execute("UPDATE memories SET invalid_at=NULL, superseded_by=NULL WHERE id=? AND owner=?"
                                " AND superseded_by=?", (int(old), owner, int(new)))
                out["updated"] += cur.rowcount
            for mid in j.get("deleted") or []:
                cur = c.execute("UPDATE memories SET invalid_at=NULL WHERE id=? AND owner=? AND status='active'",
                                (int(mid), owner))
                out["deleted"] += cur.rowcount
            c.commit()
        finally:
            c.close()
        return out

    def promise_undo(self, pid: int, owner: str = "", reopen: bool = False) -> bool:
        """v5.15 撤销整理时用：reopen=True 把「做到了」改回没兑现；否则把这条约定删掉。"""
        c = self._conn()
        try:
            if reopen:
                cur = c.execute("UPDATE promises SET status='open', done_at=NULL WHERE id=? AND owner=? AND status='done'",
                                (int(pid), owner))
            else:
                cur = c.execute("DELETE FROM promises WHERE id=? AND owner=? AND status='open'", (int(pid), owner))
            c.commit()
            return cur.rowcount > 0
        finally:
            c.close()

    def _attach_quote(self, mid: int, owner: str, text: str, quotes: Optional[List[str]]) -> bool:
        """在原话里找跟这条记忆最沾边的一句，存成出处。都不沾边就不挂（宁缺毋滥）。"""
        best, bq = 0.0, ""
        for qt in quotes or []:
            qt = (qt or "").strip()
            if not qt:
                continue
            sc = max(coverage(text, qt), coverage(qt, text) * 0.8)
            if sc > best:
                best, bq = sc, qt
        if best < 0.3 or not bq:
            return False
        return self._set_flag(mid, owner, "quote", safe_text(mask_private(bq))[:120])

    # ══════════════════════════════════════════════ v5.1 把反复发生的旧事归纳成习惯
    def consolidate_material(self, owner: str = "", min_group: int = 3, max_groups: int = 3,
                             min_age_days: float = 7.0, now: Optional[float] = None) -> List[List[Dict[str, Any]]]:
        """找「同一类事反复发生、单条已经开始淡了」的几组经历。

        条件：经历类、有效、没隐藏、没被归纳过、记了 ≥ min_age_days 天、强度 < 0.55。
        分组：挂在同一个人/物下，或者字面相近（实词二元组 Jaccard ≥ 0.3）。"""
        now = now if now is not None else time.time()
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT id, text, created_at FROM memories WHERE owner=? AND status='active'"
                " AND invalid_at IS NULL AND hidden=0 AND kind='episodic' AND rolled_into IS NULL"
                " AND created_at<=? AND importance<0.55 ORDER BY created_at DESC LIMIT 300",
                (owner, now - min_age_days * 86400)).fetchall()
            ids = [r[0] for r in rows]
            ent_of: Dict[int, set] = {}
            if ids:
                for mid, eid in c.execute("SELECT memory_id, entity_id FROM memory_entities WHERE memory_id IN (%s)"
                                          % ",".join("?" * len(ids)), ids):
                    ent_of.setdefault(mid, set()).add(eid)
        finally:
            c.close()
        items = [dict(r) for r in rows]
        grams = {d["id"]: content_grams(d["text"]) for d in items}
        parent = {d["id"]: d["id"] for d in items}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                ga, gb = grams[a["id"]], grams[b["id"]]
                jac = len(ga & gb) / len(ga | gb) if ga and gb else 0.0
                if jac >= 0.3 or (ent_of.get(a["id"], set()) & ent_of.get(b["id"], set()) and jac >= 0.12):
                    parent[find(a["id"])] = find(b["id"])
        groups: Dict[int, List[Dict[str, Any]]] = {}
        for d in items:
            groups.setdefault(find(d["id"]), []).append(d)
        out = [sorted(gp, key=lambda x: x["created_at"])[:8] for gp in groups.values() if len(gp) >= min_group]
        out.sort(key=len, reverse=True)
        return out[:max_groups]

    def add_habit(self, text: str, evidence: List[int], owner: str = "",
                  embedding: Optional[List[float]] = None, emb_model: str = "") -> int:
        """归纳出的习惯：kind=habit，依据是那几条经历（原文都留着，只是标上 rolled_into）。"""
        text = safe_text(mask_private((text or "").strip()))[:80]
        if not text or looks_like_instruction(text) or len(evidence) < 2:
            return 0
        mid, merged = self.add_ex(text, owner, "habit", 0.6, embedding=embedding,
                                  embedding_model=emb_model if embedding else "", source="consolidate")
        if not mid:
            return 0
        if not merged:
            self._set_flag(mid, owner, "evidence", ",".join(str(int(i)) for i in evidence[:10]))
            self.set_confidence(mid, owner, "归纳")
        c = self._conn()
        try:
            c.executemany("UPDATE memories SET rolled_into=? WHERE id=? AND owner=? AND rolled_into IS NULL",
                          [(mid, int(i), owner) for i in evidence[:10]])
            c.commit()
        finally:
            c.close()
        return mid

    # ══════════════════════════════════════════════ v4.0 反思（Generative Agents）
    def reflect_material(self, owner: str = "", since: float = 0.0,
                         limit: int = 30) -> List[Dict[str, Any]]:
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT id, text, kind, created_at FROM memories WHERE owner=? AND status='active'"
                " AND invalid_at IS NULL AND hidden=0 AND kind NOT IN ('reflection','taboo')"
                " AND created_at>=? ORDER BY weight DESC, created_at DESC LIMIT ?",
                (owner, since, limit)).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    def add_reflection(self, text: str, evidence: List[int], owner: str = "",
                       embedding: Optional[List[float]] = None, emb_model: str = "") -> int:
        mid = self.add(text, owner, "reflection", 0.6, embedding=embedding,
                       embedding_model=emb_model if embedding else "", source="reflect")
        if mid:
            self._set_flag(mid, owner, "evidence", ",".join(str(int(i)) for i in evidence[:10]))
            self.set_confidence(mid, owner, "归纳")
        return mid

    def reflections(self, owner: str = "", limit: int = 10) -> List[Dict[str, Any]]:
        c = self._conn()
        try:
            rows = c.execute("SELECT id, text, evidence, created_at FROM memories WHERE owner=?"
                             " AND kind='reflection' AND status='active' AND invalid_at IS NULL"
                             " AND hidden=0 ORDER BY created_at DESC LIMIT ?",
                             (owner, limit)).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    # ══════════════════════════════════════════════ v4.0 顺带想起（沉睡唤醒）
    def alias_add(self, canonical: str, alias: str, owner: str = "") -> int:
        canonical = (canonical or "").strip()
        alias = (alias or "").strip()
        if not canonical or not alias or canonical == alias:
            return 0
        c = self._conn()
        try:
            dup = c.execute(
                "SELECT id FROM aliases WHERE owner=? AND canonical=? AND alias=?",
                (owner, canonical, alias),
            ).fetchone()
            if dup:
                return int(dup[0])
            cur = c.execute(
                "INSERT INTO aliases (owner, canonical, alias) VALUES (?,?,?)",
                (owner, canonical, alias),
            )
            c.commit()
            return int(cur.lastrowid or 0)
        finally:
            c.close()

    def alias_expand(self, query: str, owner: str = "") -> str:
        """查询串里的别称替换为本名（长别称优先，避免子串误替换）。"""
        q = query or ""
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT canonical, alias FROM aliases WHERE owner=?", (owner,)
            ).fetchall()
        finally:
            c.close()
        for r in sorted(rows, key=lambda x: -len(x["alias"])):
            if r["alias"] in q:
                q = q.replace(r["alias"], r["canonical"])
        return q

    def alias_list(self, owner: str = "") -> List[Dict[str, Any]]:
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT * FROM aliases WHERE owner=? ORDER BY id DESC", (owner,)
            ).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    # ══════════════════════════════════════════════ v3.3 时间窗检索
    def synonym_add(self, words: List[str], owner: str = "") -> int:
        ws = [w.strip() for w in words if w and w.strip()]
        ws = list(dict.fromkeys(ws))
        if len(ws) < 2:
            return 0
        c = self._conn()
        try:
            rows = c.execute("SELECT id, grp FROM synonyms WHERE owner=?", (owner,)).fetchall()
            merged, drop = set(ws), []
            for r in rows:
                g = set(r["grp"].split(","))
                if g & merged:
                    merged |= g
                    drop.append(r["id"])
            for i in drop:
                c.execute("DELETE FROM synonyms WHERE id=?", (i,))
            cur = c.execute("INSERT INTO synonyms (owner, grp) VALUES (?, ?)",
                            (owner, ",".join(sorted(merged))))
            c.commit()
            return int(cur.lastrowid or 0)
        finally:
            c.close()

    def synonym_list(self, owner: str = "") -> List[List[str]]:
        c = self._conn()
        try:
            rows = c.execute("SELECT grp FROM synonyms WHERE owner=?", (owner,)).fetchall()
        finally:
            c.close()
        return [r["grp"].split(",") for r in rows]

    def synonym_del(self, word: str, owner: str = "") -> bool:
        c = self._conn()
        try:
            n = 0
            for r in c.execute("SELECT id, grp FROM synonyms WHERE owner=?", (owner,)).fetchall():
                g = r["grp"].split(",")
                if word in g:
                    g.remove(word)
                    if len(g) < 2:
                        c.execute("DELETE FROM synonyms WHERE id=?", (r["id"],))
                    else:
                        c.execute("UPDATE synonyms SET grp=? WHERE id=?", (",".join(g), r["id"]))
                    n += 1
            c.commit()
            return n > 0
        finally:
            c.close()

    def synonym_expand(self, query: str, owner: str = "") -> List[str]:
        """返回同义改写后的额外查询串（不含原串）。"""
        q = query or ""
        out: List[str] = []
        for g in self.synonym_list(owner):
            for w in sorted(g, key=len, reverse=True):
                if w and w in q:
                    for o in g:
                        if o != w:
                            out.append(q.replace(w, o))
                    break
        return list(dict.fromkeys(out))[:8]

    # ── 否定识别：找可能被新说法推翻的旧记忆
    def related(self, mid: int, owner: str = "", limit: int = 5) -> List[Dict[str, Any]]:
        a = self.get(mid)
        if not a or a["owner"] != owner:
            return []
        tags = {t for t in (a.get("tags") or "").split(",") if t}
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT id, text, tags, created_at, importance FROM memories WHERE owner=?"
                " AND status='active' AND invalid_at IS NULL AND hidden=0 AND id<>?",
                (owner, mid)).fetchall()
            emo = {r[0] for r in c.execute(
                "SELECT e2.memory_id FROM emotions e1 JOIN emotions e2 ON e1.emotion=e2.emotion"
                " WHERE e1.memory_id=? AND e2.memory_id IS NOT NULL", (mid,))}
        finally:
            c.close()
        out = []
        for r in rows:
            why, score = [], 0.0
            share = tags & {t for t in (r["tags"] or "").split(",") if t}
            if share:
                why.append("同标签 " + ",".join(sorted(share)))
                score += 0.5
            sim = text_similarity(a["text"], r["text"])
            if sim >= 0.15:
                why.append("说的相近")
                score += sim
            if abs((r["created_at"] or 0) - (a["created_at"] or 0)) < 86400:
                why.append("同一天")
                score += 0.2
            if r["id"] in emo:
                why.append("同一种心情")
                score += 0.3
            if why:
                d = dict(r)
                d["_why"] = "·".join(why)
                d["_score"] = score
                out.append(d)
        out.sort(key=lambda x: -x["_score"])
        return out[:limit]

    # ── 年表 / 人物
    def person(self, name: str, owner: str = "", limit: int = 15) -> Dict[str, Any]:
        name = (name or "").strip()
        c = self._conn()
        try:
            canon = c.execute("SELECT canonical FROM aliases WHERE owner=? AND alias=?",
                              (owner, name)).fetchone()
            canonical = canon[0] if canon else name
            names = [canonical] + [r[0] for r in c.execute(
                "SELECT alias FROM aliases WHERE owner=? AND canonical=?", (owner, canonical))]
            cond = " OR ".join(["instr(text, ?)>0"] * len(names))
            rows = c.execute(
                "SELECT id, text, kind, importance, created_at FROM memories WHERE owner=?"
                " AND status='active' AND invalid_at IS NULL AND hidden=0 AND (" + cond + ")"
                " ORDER BY created_at DESC LIMIT ?",
                [owner] + list(names) + [max(1, min(limit, 50))]).fetchall()
            moods = c.execute(
                "SELECT e.emotion, COUNT(*) n FROM emotions e WHERE e.owner=? AND ("
                + " OR ".join(["instr(e.trigger, ?)>0"] * len(names)) + ") GROUP BY e.emotion"
                " ORDER BY n DESC LIMIT 3",
                [owner] + list(names)).fetchall()
        finally:
            c.close()
        return {"name": canonical, "aliases": names[1:], "memories": [dict(r) for r in rows],
                "moods": [(r[0], r[1]) for r in moods]}

    # ── 月报 / 心情日历
    def timeline(self, owner: str = "", tag: str = "", keyword: str = "",
                 limit: int = 30) -> List[Dict[str, Any]]:
        sql = ("SELECT id, text, tags, COALESCE(valid_at, created_at) AS t FROM memories"
               " WHERE owner=? AND status='active' AND invalid_at IS NULL AND hidden=0")
        args: List[Any] = [owner]
        if tag:
            sql += " AND instr(',' || tags || ',', ?)>0"
            args.append("," + tag + ",")
        if keyword:
            sql += " AND instr(lower(text), ?)>0"
            args.append(keyword.lower())
        sql += " ORDER BY t ASC LIMIT ?"
        args.append(max(1, min(limit, 100)))
        c = self._conn()
        try:
            rows = c.execute(sql, args).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]


# ══════════════════════════════════════════════════════════════ 记忆存储 · 管理：隐藏/锁/误记/有效期/权重、合并与矛盾、翻页详情、体检瘦身、备份、导入导出、周报月报、搜索历史。（v5.4 及以前是 store_admin.py）
#
# 由 store.MemoryStore 继承使用；所有方法都只通过 self._conn() 拿连接。

class AdminMixin:
    def set_hidden(self, mid: int, owner: str, on: bool) -> bool:
        return self._set_flag(mid, owner, "hidden", 1 if on else 0)

    def set_confidence(self, mid: int, owner: str, conf: str) -> bool:
        return self._set_flag(mid, owner, "confidence", conf)

    def hidden_list(self, owner: str = "", limit: int = 20) -> List[Dict[str, Any]]:
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT id, text FROM memories WHERE status='active' AND owner=? AND hidden=1"
                " ORDER BY created_at DESC LIMIT ?", (owner, max(1, min(limit, 50)))).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    # ── 同义词
    def contradiction_candidates(self, text: str, owner: str = "",
                                 exclude_id: int = 0, limit: int = 3) -> List[Dict[str, Any]]:
        core = negation_core(text)
        if len(core) < 2:
            return []
        hits = self.search(core, owner, limit + 1, include_hidden=True)
        return [h for h in hits if h["id"] != exclude_id and h["_sim"] >= 0.25
                and not negation_core(h["text"])][:limit]

    # ── 合并
    def similar_to(self, text: str, owner: str = "", threshold: float = 0.6,
                   exclude_id: int = 0, limit: int = 3) -> List[Dict[str, Any]]:
        hits = self.search(text, owner, limit + 2, include_hidden=True)
        return [h for h in hits if h["id"] != exclude_id and h["_sim"] >= threshold][:limit]

    def merge(self, keep_id: int, drop_id: int, owner: str = "", new_text: str = "") -> bool:
        a, b = self.get(keep_id), self.get(drop_id)
        if not a or not b or a["owner"] != owner or b["owner"] != owner or keep_id == drop_id:
            return False
        if a.get("locked") or b.get("locked"):
            return False
        text = (new_text or "").strip() or (
            a["text"] if b["text"] in a["text"]
            else b["text"] if a["text"] in b["text"]
            else a["text"] + "；" + b["text"])
        tags = ",".join(sorted({t for t in (a.get("tags") or "").split(",") + (b.get("tags") or "").split(",") if t}))
        c = self._conn()
        try:
            now = time.time()
            if text != a["text"]:
                c.execute("INSERT INTO revisions (memory_id, old_text, new_text, ts, source)"
                          " VALUES (?,?,?,?, 'merge')", (keep_id, a["text"], text, now))
            c.execute("UPDATE memories SET weight=? WHERE id=?",
                      (max(a.get("weight") or a["importance"], b.get("weight") or b["importance"]),
                       keep_id))
            c.execute("UPDATE memories SET text=?, importance=?, access_count=?, tags=?,"
                      " pinned=?, favorite=? WHERE id=?",
                      (text, max(a["importance"], b["importance"]),
                       (a["access_count"] or 0) + (b["access_count"] or 0), tags,
                       max(a.get("pinned") or 0, b.get("pinned") or 0),
                       max(a.get("favorite") or 0, b.get("favorite") or 0), keep_id))
            c.execute("UPDATE memories SET status='deleted', superseded_by=? WHERE id=?",
                      (keep_id, drop_id))
            c.execute("UPDATE emotions SET memory_id=? WHERE memory_id=?", (keep_id, drop_id))
            c.execute("INSERT OR IGNORE INTO memory_entities SELECT ?, entity_id FROM"
                      " memory_entities WHERE memory_id=?", (keep_id, drop_id))
            c.commit()
            return True
        finally:
            c.close()

    # ── 关系（手机版「星图」：一条记忆的邻居）
    def set_locked(self, mid: int, owner: str, on: bool) -> bool:
        c = self._conn()
        try:
            cur = c.execute("UPDATE memories SET locked=? WHERE id=? AND owner=? AND status='active'",
                            (1 if on else 0, mid, owner))
            c.commit()
            return cur.rowcount > 0
        finally:
            c.close()

    def set_weight(self, mid: int, owner: str, w: float) -> bool:
        return self._set_flag(mid, owner, "weight", max(0.0, min(1.0, float(w))))

    def set_expiry(self, mid: int, owner: str, ts: Optional[float]) -> bool:
        return self._set_flag(mid, owner, "expires_at", ts)

    def mark_mistaken(self, mid: int, owner: str) -> bool:
        """误记：不算删除，单独一个状态，/记忆 恢复 可撤回。"""
        c = self._conn()
        try:
            cur = c.execute("UPDATE memories SET status='mistaken' WHERE id=? AND owner=?"
                            " AND status='active' AND locked=0", (mid, owner))
            c.commit()
            return cur.rowcount > 0
        finally:
            c.close()

    def mistaken_list(self, owner: str = "", limit: int = 20) -> List[Dict[str, Any]]:
        c = self._conn()
        try:
            rows = c.execute("SELECT id, text FROM memories WHERE owner=? AND status='mistaken'"
                             " ORDER BY id DESC LIMIT ?", (owner, limit)).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    def page(self, owner: str = "", page: int = 1, per: int = 8,
             kind: str = "") -> Tuple[List[Dict[str, Any]], int]:
        """翻页浏览（手机一屏 8 条）。返回 (行, 总页数)。"""
        where = ("owner=? AND status='active' AND invalid_at IS NULL AND hidden=0"
                 + (" AND kind=?" if kind else ""))
        args: List[Any] = [owner] + ([kind] if kind else [])
        c = self._conn()
        try:
            total = int(c.execute("SELECT COUNT(*) FROM memories WHERE " + where, args).fetchone()[0])
            pages = max(1, (total + per - 1) // per)
            page = max(1, min(page, pages))
            rows = c.execute("SELECT id, text, kind, importance, weight, pinned, locked FROM memories"
                             " WHERE " + where + " ORDER BY pinned DESC, created_at DESC"
                             " LIMIT ? OFFSET ?", args + [per, (page - 1) * per]).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows], pages

    def detail(self, mid: int, owner: str = "") -> Optional[Dict[str, Any]]:
        """记忆详情页：年龄/新鲜度/热度/强度/权重/来源/可信/实体/修订/关系。"""
        c = self._conn()
        try:
            r = c.execute("SELECT * FROM memories WHERE id=? AND owner=?", (mid, owner)).fetchone()
            if not r:
                return None
            d = dict(r)
            d.pop("embedding", None)
            d["_has_vec"] = bool(r["embedding"])
            d["_entities"] = [x[0] for x in c.execute(
                "SELECT e.name FROM memory_entities me JOIN entities e ON e.id=me.entity_id"
                " WHERE me.memory_id=?", (mid,))]
            d["_revisions"] = int(c.execute("SELECT COUNT(*) FROM revisions WHERE memory_id=?",
                                            (mid,)).fetchone()[0])
            d["_relations"] = [dict(x) for x in c.execute(
                "SELECT src, rel, dst, invalid_at FROM relations WHERE memory_id=?", (mid,))]
        finally:
            c.close()
        now = time.time()
        d["_age_days"] = round((now - float(d["created_at"])) / 86400.0, 1)
        last = d.get("last_access_at") or d["created_at"]
        d["_idle_days"] = round((now - float(last)) / 86400.0, 1)
        d["_phase"] = phase_of(float(d["importance"] or 0.5))
        return d

    def add_many(self, lines: List[str], owner: str = "", kind: str = "auto",
                 importance: float = 0.5, source: str = "batch") -> List[int]:
        ids = []
        for ln in lines:
            ln = (ln or "").strip().lstrip("-•*·").strip()
            if ln:
                # v5.10：以前一律当「经历」，「他住在长沙」也跑进「这几天的事」里。没指定类别就按句子猜一下
                k = kind if kind != "auto" else guess_kind(ln)
                mid = self.add(ln, owner, k, importance if kind != "auto" or k == "episodic" else
                               {"taboo": 0.75, "preference": 0.6, "semantic": 0.6}.get(k, importance), source=source)
                if mid:
                    ids.append(mid)
        return ids

    def missing_vectors(self, owner: str = "", limit: int = 30, model: str = "") -> List[Dict[str, Any]]:
        """没有向量的；v5.3 起也包括别的模型算的（换了向量模型以后要重算）。没向量的先补。"""
        c = self._conn()
        try:
            rows = c.execute("SELECT id, text FROM memories WHERE owner=? AND status='active'"
                             " AND (embedding IS NULL OR (?<>'' AND COALESCE(embedding_model, '')<>''"
                             " AND embedding_model<>?))"
                             " ORDER BY embedding IS NOT NULL, weight DESC, id DESC LIMIT ?",
                             (owner, model or "", model or "", limit)).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    def set_vector(self, mid: int, vec: List[float], model: str = "") -> None:
        c = self._conn()
        try:
            c.execute("UPDATE memories SET embedding=?, embedding_model=? WHERE id=?",
                      (pack_vec(vec), model, mid))
            c.commit()
        finally:
            c.close()

    # ══════════════════════════════════════════════ v4.0 体检 / 瘦身
    def health_check(self, owner: str = "") -> Dict[str, Any]:
        c = self._conn()
        try:
            def n(sql, args=()):
                return int(c.execute(sql, args).fetchone()[0])
            out = {
                "active": n("SELECT COUNT(*) FROM memories WHERE owner=? AND status='active'"
                            " AND invalid_at IS NULL", (owner,)),
                "invalid": n("SELECT COUNT(*) FROM memories WHERE owner=? AND invalid_at IS NOT NULL",
                             (owner,)),
                "deleted": n("SELECT COUNT(*) FROM memories WHERE owner=? AND status='deleted'", (owner,)),
                "mistaken": n("SELECT COUNT(*) FROM memories WHERE owner=? AND status='mistaken'", (owner,)),
                "hidden": n("SELECT COUNT(*) FROM memories WHERE owner=? AND hidden=1", (owner,)),
                "no_vec": n("SELECT COUNT(*) FROM memories WHERE owner=? AND status='active'"
                            " AND embedding IS NULL", (owner,)),
                "dups": n("SELECT COUNT(*) FROM (SELECT text FROM memories WHERE owner=? AND"
                          " status='active' GROUP BY text HAVING COUNT(*)>1)", (owner,)),
                "entities": n("SELECT COUNT(*) FROM entities WHERE owner=?", (owner,)),
                "relations": n("SELECT COUNT(*) FROM relations WHERE owner=? AND invalid_at IS NULL",
                               (owner,)),
                "reflections": n("SELECT COUNT(*) FROM memories WHERE owner=? AND kind='reflection'"
                                 " AND status='active'", (owner,)),
                "emotions": n("SELECT COUNT(*) FROM emotions WHERE owner=?", (owner,)),
            }
            if self.fts:
                try:
                    c.execute("INSERT INTO memories_fts(memories_fts) VALUES ('integrity-check')")
                    out["fts"] = "正常"
                except sqlite3.DatabaseError:
                    out["fts"] = "损坏（/记忆 重建索引）"
            else:
                out["fts"] = "不可用（SQLite 太老，退回关键词）"
        finally:
            c.close()
        try:
            out["db_mb"] = round(self.path.stat().st_size / 1048576, 2)
        except OSError:
            out["db_mb"] = -1
        try:
            import shutil
            out["disk_free_mb"] = int(shutil.disk_usage(str(self.path.parent)).free / 1048576)
        except Exception:
            out["disk_free_mb"] = -1
        return out

    def slim(self, owner: str = "", trash_days: int = 30, emotion_days: int = 365,
             vacuum: bool = True) -> Dict[str, int]:
        """数据瘦身：清回收站旧条目、旧心情流水、搜索历史，再 VACUUM（vacuum=False 时不压缩，自动瘦身用）。"""
        now = time.time()
        c = self._conn()
        try:
            # v5.17.2.4 按「什么时候删的」算 30 天（以前按记下的时间：两个月前记下、今天才删的，下次瘦身就没了）
            old = [r[0] for r in c.execute(
                "SELECT id FROM memories WHERE owner=? AND status IN ('deleted','mistaken')"
                " AND COALESCE(deleted_at, created_at)<? AND locked=0", (owner, now - trash_days * 86400))]
            for mid in old:
                c.execute("DELETE FROM memory_entities WHERE memory_id=?", (mid,))
                c.execute("DELETE FROM revisions WHERE memory_id=?", (mid,))
                c.execute("DELETE FROM graph_scan WHERE memory_id=?", (mid,))
                c.execute("DELETE FROM memories WHERE id=?", (mid,))
            e = c.execute("DELETE FROM emotions WHERE owner=? AND ts<? AND memory_id IS NULL",
                          (owner, now - emotion_days * 86400)).rowcount
            c.execute("DELETE FROM search_log WHERE owner=? AND ts<?", (owner, now - 30 * 86400))
            c.commit()
        finally:
            c.close()
        if not vacuum:
            return {"purged": len(old), "emotions": int(e or 0)}
        c = sqlite3.connect(str(self.path), timeout=10)
        try:
            c.execute("VACUUM")
        except sqlite3.DatabaseError:
            pass
        finally:
            c.close()
        return {"purged": len(old), "emotions": int(e or 0)}

    # ══════════════════════════════════════════════ v4.0 实体 / 关系（Graphiti 轻量版）
    # ══════════════════════════════════════════════ v4.0 生命周期
    def log_search(self, owner: str, q: str, hits: int) -> None:
        c = self._conn()
        try:
            c.execute("INSERT INTO search_log (owner, q, hits, ts) VALUES (?,?,?,?)",
                      (owner, (q or "")[:60], int(hits), time.time()))
            c.execute("DELETE FROM search_log WHERE id IN (SELECT id FROM search_log"
                      " WHERE owner=? ORDER BY id DESC LIMIT -1 OFFSET 200)", (owner,))
            c.commit()
        finally:
            c.close()

    def search_history(self, owner: str, limit: int = 10) -> List[Dict[str, Any]]:
        c = self._conn()
        try:
            rows = c.execute("SELECT q, hits, ts FROM search_log WHERE owner=?"
                             " ORDER BY id DESC LIMIT ?", (owner, limit)).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows]

    def suggest(self, query: str, owner: str = "", limit: int = 5) -> List[str]:
        """检索建议：没找到时，给出库里存在的、跟查询有字重合的实体名/标签/别名。"""
        q = normalize(query)
        chars = {ch for ch in q if not ch.isspace()}
        if not chars:
            return []
        c = self._conn()
        try:
            names = [r[0] for r in c.execute("SELECT name FROM entities WHERE owner=?", (owner,))]
            names += [r[0] for r in c.execute("SELECT alias FROM aliases WHERE owner=?", (owner,))]
            for (tg,) in c.execute("SELECT DISTINCT tags FROM memories WHERE owner=?"
                                   " AND status='active' AND tags<>''", (owner,)):
                names += [t for t in tg.split(",") if t]
        finally:
            c.close()
        sc = []
        for n in set(names):
            ov = len(chars & set(n.lower()))
            if ov:
                sc.append((ov / max(len(set(n)), 1), n))
        sc.sort(reverse=True)
        return [n for _, n in sc[:limit]]

    # ─────────────────────────────── 加固（被想起）
    def export_all(self, owner: str = "") -> Dict[str, Any]:
        c = self._conn()
        try:
            mems = c.execute(
                "SELECT * FROM memories WHERE owner=? AND status='active'", (owner,)
            ).fetchall()
            emos = c.execute("SELECT * FROM emotions WHERE owner=?", (owner,)).fetchall()
            proms = c.execute("SELECT * FROM promises WHERE owner=?", (owner,)).fetchall()
            alis = c.execute("SELECT * FROM aliases WHERE owner=?", (owner,)).fetchall()
            syns = c.execute("SELECT grp FROM synonyms WHERE owner=?", (owner,)).fetchall()
            rels = c.execute("SELECT src, rel, dst, valid_at, invalid_at FROM relations"
                             " WHERE owner=?", (owner,)).fetchall()
        finally:
            c.close()
        memories = []
        for r in mems:
            d = dict(r)
            vec = unpack_vec(d.pop("embedding", None))
            d["embedding"] = list(vec) if vec is not None else None
            memories.append(d)
        # v5.9：生日 / 纪念日、认识的那天、她自己说过的事（以前导出里没有，换机器就丢了）
        days_raw = self.state_get("days:" + owner, "")
        try:
            days = json.loads(days_raw).get("items", []) if days_raw else []
        except (ValueError, AttributeError):
            days = []
        try:
            met = float(self.state_get("met:" + owner, "") or 0)
        except ValueError:
            met = 0.0
        try:
            sf = json.loads(self.state_get("self_facts", "") or "{}").get("items", [])
        except (ValueError, AttributeError):
            sf = []
        return {"version": "5.9.1", "owner": owner, "exported_at": time.time(),
                "memories": memories, "emotions": [dict(r) for r in emos],
                "promises": [dict(r) for r in proms], "aliases": [dict(r) for r in alis],
                "synonyms": [r[0].split(",") for r in syns],
                "relations": [dict(r) for r in rels],
                "days": days, "met": met, "self_facts": [x for x in sf if not x.get("gone")]}

    def import_all(self, data: Dict[str, Any], owner: str = "") -> Dict[str, int]:
        counts = {"memories": 0, "emotions": 0, "promises": 0, "aliases": 0}
        c = self._conn()
        try:
            for m in data.get("memories", []):
                text = (m.get("text") or "").strip()
                if not text:
                    continue
                dup = c.execute(
                    "SELECT id FROM memories WHERE owner=? AND text=? AND status='active'",
                    (owner, text),
                ).fetchone()
                if dup:
                    continue
                vec = m.get("embedding")
                c.execute(
                    "INSERT INTO memories (owner, text, kind, topic, importance,"
                    " created_at, last_access_at, access_count, sentiment, valence,"
                    " arousal, embedding, embedding_model, source, valid_at,"
                    " invalid_at, superseded_by, tags, pinned, favorite)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (owner, text, m.get("kind") or "episodic", m.get("topic"),
                     float(m.get("importance") or 0.5),
                     float(m.get("created_at") or time.time()),
                     m.get("last_access_at"), int(m.get("access_count") or 0),
                     m.get("sentiment"), m.get("valence"), m.get("arousal"),
                     pack_vec(vec) if vec else None, m.get("embedding_model") or "",
                     m.get("source") or "import",
                     float(m.get("valid_at") or m.get("created_at") or time.time()),
                     m.get("invalid_at"), None,     # v5.17.2.4 导出库的编号在这里指的是别的记忆（可能是别人的），不搬
                     m.get("tags") or "", int(m.get("pinned") or 0),
                     int(m.get("favorite") or 0)),
                )
                if m.get("hooks"):     # v5.9.1：钩子词一起带过来（老的导出文件没有这一列，照样能导）
                    c.execute("UPDATE memories SET hooks=? WHERE id=last_insert_rowid()",
                              (str(m.get("hooks"))[:120],))
                counts["memories"] += 1
            for e in data.get("emotions", []):
                ts_ = float(e.get("ts") or time.time())
                emo_ = e.get("emotion") or "中性"
                # v5.17.2.5 同一份文件导两次不翻倍（同一个人、同一时刻、同一种情绪算同一条）
                if c.execute("SELECT 1 FROM emotions WHERE owner=? AND ts=? AND emotion=? LIMIT 1",
                             (owner, ts_, emo_)).fetchone():
                    continue
                c.execute(
                    "INSERT INTO emotions (owner, ts, emotion, valence, arousal,"
                    " intensity, memory_id, trigger) VALUES (?,?,?,?,?,?,?,?)",
                    (owner, ts_, emo_, float(e.get("valence") or 0),
                     float(e.get("arousal") or 0.2), float(e.get("intensity") or 0.6),
                     None, e.get("trigger") or ""),
                )
                counts["emotions"] += 1
            for p in data.get("promises", []):
                text = (p.get("text") or "").strip()
                if not text:
                    continue
                dup = c.execute(
                    "SELECT id FROM promises WHERE owner=? AND text=?", (owner, text)
                ).fetchone()
                if dup:
                    continue
                c.execute(
                    "INSERT INTO promises (owner, text, created_at, due_at, status, done_at)"
                    " VALUES (?,?,?,?,?,?)",
                    (owner, text, float(p.get("created_at") or time.time()),
                     p.get("due_at"), p.get("status") or "open", p.get("done_at")),
                )
                counts["promises"] += 1
            for a in data.get("aliases", []):
                if a.get("canonical") and a.get("alias"):
                    c.execute(
                        "INSERT OR IGNORE INTO aliases (owner, canonical, alias)"
                        " VALUES (?,?,?)", (owner, a["canonical"], a["alias"]),
                    )
                    counts["aliases"] += 1
            c.commit()
        finally:
            c.close()
        for r in data.get("relations", []) or []:
            if isinstance(r, dict) and not r.get("invalid_at"):
                self.relation_add(r.get("src", ""), r.get("rel", ""), r.get("dst", ""), owner)
        # v4：weight / 锁 / 有效期随文本回填
        c = self._conn()
        try:
            for mm in data.get("memories", []):
                if mm.get("text") and (mm.get("weight") is not None or mm.get("locked")):
                    c.execute("UPDATE memories SET weight=COALESCE(?, weight), locked=?,"
                              " expires_at=? WHERE owner=? AND text=? AND status='active'",
                              (mm.get("weight"), int(mm.get("locked") or 0), mm.get("expires_at"),
                               owner, mm["text"].strip()))
                if mm.get("text") and (mm.get("quote") or mm.get("confidence")):   # v5.1：出处、可信度
                    c.execute("UPDATE memories SET quote=COALESCE(quote, ?), confidence=COALESCE(confidence, ?)"
                              " WHERE owner=? AND text=? AND status='active'",
                              (mm.get("quote"), mm.get("confidence"), owner, mm["text"].strip()))
            c.commit()
        finally:
            c.close()
        for g in data.get("synonyms", []) or []:
            if isinstance(g, list) and self.synonym_add(g, owner):
                counts["synonyms"] = counts.get("synonyms", 0) + 1
        # v5.9：生日 / 纪念日（同名同日子不重复）、认识的那天（取早的）、她自己说过的事（同样的不重复）
        days_in = [x for x in (data.get("days") or []) if isinstance(x, dict) and x.get("name") and x.get("m")]
        if days_in:
            try:
                cur = json.loads(self.state_get("days:" + owner, "") or "{}")
            except ValueError:
                cur = {}
            items = list(cur.get("items") or [])
            nxt = int(cur.get("next") or (max([int(x.get("id") or 0) for x in items] or [0]) + 1))
            have = {(x.get("name"), x.get("m"), x.get("d"), x.get("cal", "公历")) for x in items}
            for x in days_in:
                key = (x.get("name"), x.get("m"), x.get("d"), x.get("cal", "公历"))
                if key in have or len(items) >= 50:
                    continue
                items.append(dict(x, id=nxt))
                nxt += 1
                have.add(key)
                counts["days"] = counts.get("days", 0) + 1
            self.state_set("days:" + owner, json.dumps({"next": nxt, "items": items}, ensure_ascii=False))
        try:
            met_in = float(data.get("met") or 0)
        except (TypeError, ValueError):
            met_in = 0.0
        if met_in > 0:
            try:
                cur_met = float(self.state_get("met:" + owner, "") or 0)
            except ValueError:
                cur_met = 0.0
            if not cur_met or met_in < cur_met:
                self.state_set("met:" + owner, str(met_in))
        sf_in = [x for x in (data.get("self_facts") or []) if isinstance(x, dict) and x.get("text") and x.get("cat")]
        if sf_in:
            try:
                cur = json.loads(self.state_get("self_facts", "") or "{}")
            except ValueError:
                cur = {}
            items = list(cur.get("items") or [])
            nxt = int(cur.get("next") or (max([int(x.get("id") or 0) for x in items] or [0]) + 1))
            have = {x.get("text") for x in items if not x.get("gone")}
            for x in sf_in:
                if x["text"] in have or looks_like_instruction(x["text"]):
                    continue
                items.append(dict(x, id=nxt))
                nxt += 1
                have.add(x["text"])
                counts["self_facts"] = counts.get("self_facts", 0) + 1
            self.state_set("self_facts", json.dumps({"next": nxt, "items": items[-200:]}, ensure_ascii=False))
        return counts

    # ══════════════════════════════════════════════ v3.3 周报 / 健康
    def weekly_stats(self, owner: str = "", days: int = 7,
                     now: Optional[float] = None) -> Dict[str, Any]:
        now = now if now is not None else time.time()
        since = now - days * 86400
        base = self.stats(owner)
        c = self._conn()
        try:
            def n(sql, args=()):
                return int(c.execute(sql, args).fetchone()[0])
            new = n("SELECT COUNT(*) FROM memories WHERE owner=? AND status='active'"
                    " AND invalid_at IS NULL AND created_at>=?", (owner, since))
            recalled = n("SELECT COUNT(*) FROM memories WHERE owner=? AND status='active'"
                         " AND invalid_at IS NULL AND last_access_at>=?", (owner, since))
            no_vec = n("SELECT COUNT(*) FROM memories WHERE owner=? AND status='active'"
                       " AND invalid_at IS NULL AND embedding IS NULL", (owner,))
            trash_n = n("SELECT COUNT(*) FROM memories WHERE owner=? AND status='deleted'",
                        (owner,))
            sunk = c.execute(
                "SELECT id, text, importance FROM memories WHERE owner=? AND status='active'"
                " AND invalid_at IS NULL AND importance<0.30"
                " ORDER BY importance ASC LIMIT 5", (owner,)).fetchall()
            top = c.execute(
                "SELECT id, text, access_count FROM memories WHERE owner=? AND status='active'"
                " AND invalid_at IS NULL AND access_count>0"
                " ORDER BY access_count DESC LIMIT 5", (owner,)).fetchall()
            moods = n("SELECT COUNT(*) FROM emotions WHERE owner=? AND ts>=?",
                      (owner, since))
            p_open = n("SELECT COUNT(*) FROM promises WHERE owner=? AND status='open'",
                       (owner,))
            p_done = n("SELECT COUNT(*) FROM promises WHERE owner=? AND status='done'"
                       " AND done_at>=?", (owner, since))
        finally:
            c.close()
        sunk_list = [dict(r) for r in sunk]
        return {"new": new, "recalled": recalled, "total": base["total"],
                "by_phase": base["by_phase"], "sunk": sunk_list,
                "top": [dict(r) for r in top], "moods": moods,
                "promises_open": p_open, "promises_done": p_done,
                "no_vec": no_vec, "trash_n": trash_n, "sunk_n": len(sunk_list)}
    def monthly_stats(self, owner: str = "", now: Optional[float] = None) -> Dict[str, Any]:
        st = self.weekly_stats(owner, 30, now)
        cal = self.mood_calendar(owner, 30, now)
        vals = [v for _, v, _ in cal if v is not None]
        st["mood_days"] = len(vals)
        st["mood_avg"] = (sum(vals) / len(vals)) if vals else None
        best = max(((v, d, e) for d, v, e in cal if v is not None), default=None)
        worst = min(((v, d, e) for d, v, e in cal if v is not None), default=None)
        st["best_day"], st["worst_day"] = best, worst
        c = self._conn()
        try:
            tags: Dict[str, int] = {}
            for r in c.execute("SELECT tags FROM memories WHERE owner=? AND status='active'"
                               " AND created_at>=?", (owner, (now or time.time()) - 30 * _DAY)):
                for t in (r[0] or "").split(","):
                    if t:
                        tags[t] = tags.get(t, 0) + 1
        finally:
            c.close()
        st["top_tags"] = sorted(tags.items(), key=lambda x: -x[1])[:5]
        return st

    # ── 自动备份

    def backup_db(self, folder: str, keep: int = 7, now: Optional[float] = None) -> Optional[str]:
        """v4.5：每天一份整库快照（SQLite 在线备份，不停机）。

        以前是每个说过话的人每天一份 JSON——公开群里一天能生成几百个文件。
        现在一天一个 .db，保留最近 keep 份。还原：停掉 AstrBot，把它复制成 memory.db。"""
        now = now if now is not None else time.time()
        tag = time.strftime("%Y%m%d", time.localtime(now))
        if self.state_get("last_db_backup_day") == tag:
            return None
        d = Path(folder)
        d.mkdir(parents=True, exist_ok=True)
        fp = d / f"memory_{tag}.db"
        tmp = d / f"memory_{tag}.db.tmp"
        if tmp.exists():
            tmp.unlink()
        src = self._conn()
        try:
            # VACUUM INTO（SQLite 3.27+）：一致的快照，顺带压缩；WAL 模式下也安全
            src.execute("VACUUM INTO ?", (str(tmp),))
        except sqlite3.DatabaseError:
            dst = sqlite3.connect(str(tmp))
            try:
                src.backup(dst)
            finally:
                dst.close()
        tmp.replace(fp)
        # v5.9：数据库外面的那几个文件也一起备份（以前只备份 memory.db，设定书 lore.json、人设 self.md、
        # 风格 style.md 改坏了、删了就找不回来）。放 backups/files_日期/，跟库一起轮换
        side = d / f"files_{tag}"
        for name in ("self.md", "style.md", "lore.json", "recent.md"):
            src_f = Path(self.path).parent / name
            try:
                if src_f.is_file() and src_f.stat().st_size <= 8 * 1024 * 1024:
                    side.mkdir(parents=True, exist_ok=True)
                    (side / name).write_bytes(src_f.read_bytes())
            except OSError:
                pass
        for o in sorted(d.glob("memory_*.db"))[:-keep] if keep > 0 else []:
            try:
                o.unlink()
            except OSError:
                pass
        for o in sorted(p_ for p_ in d.glob("files_*") if p_.is_dir())[:-keep] if keep > 0 else []:
            try:
                for f_ in o.iterdir():
                    f_.unlink()
                o.rmdir()
            except OSError:
                pass
        self.state_set("last_db_backup_day", tag)
        return str(fp)

    _FORGET_TABLES = ("emotions", "promises", "aliases", "synonyms", "entities", "relations", "search_log",
                      "graph_scan", "segments")
    _FORGET_STATE = ("heart", "quiet_until", "last_reflect_ts", "last_reflect_day", "last_extract",
                     "last_backup_day", "good_lines", "last_extract_journal", "extract_journals")

    def forget(self, owner: str, dry: bool = False) -> Dict[str, int]:
        """v4.7「忘掉我」：删掉这个人名下的全部数据。不进回收站，锁住的也删，删完 VACUUM。
        dry=True 只数不删。

        注意：DELETE 和随后的 VACUUM 不在同一个连接/事务里，中间没有跨线程锁；
        调用方必须保证对同一个 owner 的 forget() 和其他写入是顺序执行的（现在的
        调用方把它排进了后台单线程队列），否则 VACUUM 之前插入的新数据不会被清掉。"""
        if not owner:
            return {}
        c = self._conn()
        out: Dict[str, int] = {}
        keys = [f"{p}:{owner}" for p in self._FORGET_STATE]
        try:
            ids = [r[0] for r in c.execute("SELECT id FROM memories WHERE owner=?", (owner,))]
            ents = [r[0] for r in c.execute("SELECT id FROM entities WHERE owner=?", (owner,))]
            out["memories"] = len(ids)
            for t in self._FORGET_TABLES:
                out[t] = int(c.execute(f"SELECT COUNT(*) FROM {t} WHERE owner=?", (owner,)).fetchone()[0])
            out["state"] = int(c.execute("SELECT COUNT(*) FROM state WHERE key IN (%s)"
                                         % ",".join("?" * len(keys)), keys).fetchone()[0])
            if dry:
                return out
            for col, lst in (("memory_id", ids), ("entity_id", ents)):
                for i in range(0, len(lst), 500):
                    chunk = lst[i:i + 500]
                    c.execute(f"DELETE FROM memory_entities WHERE {col} IN (%s)"
                              % ",".join("?" * len(chunk)), chunk)
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                c.execute("DELETE FROM revisions WHERE memory_id IN (%s)" % ",".join("?" * len(chunk)), chunk)
            c.execute("DELETE FROM memories WHERE owner=?", (owner,))   # 全文索引由触发器同步删
            for t in self._FORGET_TABLES:
                c.execute(f"DELETE FROM {t} WHERE owner=?", (owner,))
            c.execute("DELETE FROM state WHERE key IN (%s)" % ",".join("?" * len(keys)), keys)
            c.commit()
        finally:
            c.close()
        try:
            v = sqlite3.connect(str(self.path), timeout=10)
            try:
                try:
                    v.execute("PRAGMA wal_checkpoint(TRUNCATE)")   # v5.17.2.4 WAL 里的旧页也抹掉
                except sqlite3.DatabaseError:
                    pass
                v.execute("VACUUM")      # 删掉的页真正从文件里抹掉
            finally:
                v.close()
        except sqlite3.DatabaseError:
            pass
        return out

    def owner_variants(self, base: str) -> List[str]:
        """v4.8：按群存时，同一个人的记忆分在 g<群号>:<人> 名下。找出这些。"""
        if not base:
            return []
        pat = "g%:" + base.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        c = self._conn()
        out = set()
        try:
            for t in ("memories", "emotions", "promises", "aliases", "synonyms", "entities", "relations"):
                for (o,) in c.execute(f"SELECT DISTINCT owner FROM {t} WHERE owner LIKE ? ESCAPE '\\'", (pat,)):
                    if o.endswith(":" + base):
                        out.add(o)
            for (k,) in c.execute("SELECT key FROM state WHERE key LIKE ? ESCAPE '\\'",
                                  ("%:" + pat,)):
                o = k.split(":", 1)[1]
                if o.endswith(":" + base):
                    out.add(o)
        finally:
            c.close()
        return sorted(out)
