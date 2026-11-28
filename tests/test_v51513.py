"""v5.15.1.3 回归测试：长图谱单独开关（graph_extract）、补图谱（memories_without_rel / _graph_backfill / relation_add 按成立时间）。

跑法（在插件目录里）：python -m pytest tests/test_v51513.py -q
最后两个用例用假的 astrbot 把整个插件拉起来跑（装了真 AstrBot 的环境会用真的）。
"""
import asyncio
import json
import logging
import sys
import tempfile
import time
from pathlib import Path

if "ROOT" not in globals():
    ROOT = Path(__file__).resolve().parents[1]

if "M" not in globals():
    sys.path.insert(0, str(ROOT))
    import brain as _brain        # noqa: E402
    import store as _store        # noqa: E402
    M = dict(vars(_store))
    M.update(vars(_brain))


def _db():
    d = tempfile.mkdtemp()
    return M["MemoryStore"](str(Path(d) / "m.db"))


def _set_time(st, mid, ts):
    c = st._conn()
    try:
        c.execute("UPDATE memories SET created_at=?, valid_at=NULL WHERE id=?", (ts, mid))
        c.commit()
    finally:
        c.close()


# ─────────────────────────────── 存储层
def test_without_rel_and_backlog():
    st = _db()
    a = st.add("他住在杭州", "u")
    b = st.add("他养了一只猫叫小橘", "u")
    c_ = st.add("他今天很累", "u")
    d = st.add("他对芒果过敏", "u")
    _set_time(st, a, 1000.0)
    _set_time(st, b, 3000.0)
    _set_time(st, c_, 2000.0)
    _set_time(st, d, 4000.0)
    st.add_reflection("他累的时候只想有人陪", [a, b], "u")          # 体会不送
    st.relation_add("他", "对…过敏", "芒果", "u", d)                  # 已经挂着关系的不送
    rows = st.memories_without_rel("u", 10)
    assert [r["id"] for r in rows] == [a, c_, b]                       # 从旧到新
    assert rows[0]["at"] == 1000.0 and rows[0]["text"] == "他住在杭州"
    assert [r["id"] for r in st.memories_without_rel("u", 2)] == [a, c_]
    assert st.memories_without_rel("别人", 10) == []                   # 按人分开
    bl = st.graph_backlog("u")
    assert bl == {"left": 3, "seen": 0, "linked": 1, "total": 4}
    st.graph_mark_seen([c_], "u")                                      # 看过、没关系的不再送
    assert [r["id"] for r in st.memories_without_rel("u", 10)] == [a, b]
    assert st.graph_backlog("u")["seen"] == 1
    assert st.graph_rescan("u") == 1                                   # 重扫：再送一遍
    assert len(st.memories_without_rel("u", 10)) == 3


def test_relation_time_order():
    st = _db()
    now = time.time()
    st.relation_add("他", "住在", "上海", "u", None, True, at=now - 100)        # 新说法先写进来
    st.relation_add("他", "住在", "杭州", "u", None, True, at=now - 10000)      # 补旧记忆：只当以前的事
    cur = [r for r in st.relations_of("他", "u") if r["invalid_at"] is None]
    assert [r["dst"] for r in cur] == ["上海"]
    old = [r for r in st.relations_of("他", "u") if r["dst"] == "杭州"][0]
    assert old["invalid_at"] is not None and old["valid_at"] < old["invalid_at"]
    st.relation_add("他", "住在", "北京", "u", None, True)                     # 现在说的：旧的作废
    cur = [r["dst"] for r in st.relations_of("他", "u") if r["invalid_at"] is None]
    assert cur == ["北京"]
    st.relation_add("他", "喜欢", "猫", "u", None, False, at=now - 5000)       # 不是单值的不互相作废
    st.relation_add("他", "喜欢", "狗", "u")
    assert {r["dst"] for r in st.relations_of("他", "u") if r["invalid_at"] is None} >= {"猫", "狗", "北京"}


def test_apply_ops_rels_switch():
    st = _db()
    ops = [{"op": "ADD", "text": "他住在杭州", "kind": "semantic", "relations": [["他", "住在", "杭州", True]]}]
    st.apply_ops(ops, "u", rels=False)
    assert st.relations_of("杭州", "u") == []
    ops2 = [{"op": "ADD", "text": "他养了一只狗叫旺财", "kind": "semantic",
             "relations": [["他", "养了", "旺财", False]]}]
    st.apply_ops(ops2, "u")
    assert [r["dst"] for r in st.relations_of("他", "u")] == ["旺财"]


def test_forget_clears_scan():
    st = _db()
    a = st.add("他住在杭州", "u")
    st.graph_mark_seen([a], "u")
    st.forget("u")
    c = st._conn()
    try:
        assert c.execute("SELECT COUNT(*) FROM graph_scan").fetchone()[0] == 0
    finally:
        c.close()


# ─────────────────────────────── 提示词和解析
def test_parse_graph():
    pg = M["parse_graph"]
    assert pg("", 3) is None and pg("不是 JSON", 3) is None and pg('{"x":1}', 3) is None
    assert pg('{"items":[]}', 3) == {}
    out = pg('好的 ```json\n{"items":[{"i":0,"relations":[["他","住在","杭州",true],["他","住在","杭州",true],'
             '["他","喜欢","他"]]},{"i":5,"relations":[["a","b","c"]]},{"i":"#2","relations":[["他","养了","小橘","false"]]}]}```', 3)
    assert out == {0: [["他", "住在", "杭州", True]], 2: [["他", "养了", "小橘", False]]}   # 去重、编号越界不要、自己连自己不要
    many = json.dumps({"items": [{"i": 0, "relations": [["他", "r%d" % k, "x"] for k in range(9)]}]})
    assert len(pg(many, 1)[0]) == 4                                     # 每条最多 4 个


def test_ground_rels_and_prompt():
    gr = M["ground_rels"]
    rels = [["他", "住在", "杭州", True], ["他", "住在", "上海", True], ["小明", "是…的朋友", "我", False]]
    assert gr(rels, "他住在杭州", "他") == [["他", "住在", "杭州", True]]   # 原文里没有的不要
    assert gr(rels, "小明是我最好的朋友", "他") == [["小明", "是…的朋友", "我", False]]
    p = M["build_graph_prompt"]([{"text": "他住在杭州"}, {"text": "他养了猫"}])
    assert p == "0. 他住在杭州\n1. 他养了猫"
    s = M["graph_system"]("哥哥")
    assert "「哥哥」" in s and "{U}" not in s and "JSON" in s


def test_schema_and_caps():
    cs = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    g = cs["graph_extract"]
    assert g["type"] == "bool" and g["default"] is True
    keys = list(cs)
    assert keys.index("graph_extract") == keys.index("auto_extract") + 1
    import runtime as _rt
    r = _rt.Runtime(1, 1, 1)
    try:
        assert r.net.caps.get("graph") == 1
    finally:
        r.close()


# ─────────────────────────────── 整个插件（假的 astrbot）
def _fake_astrbot():
    try:
        import astrbot.api.star  # noqa: F401
        return
    except Exception:
        pass
    import types

    def _deco(*a, **k):
        if len(a) == 1 and callable(a[0]) and not k:
            return a[0]
        return lambda f: f

    class _Any:
        def __call__(self, *a, **k):
            return _deco(*a, **k)

        def __getattr__(self, name):
            return _Any()

    class _Filter:
        def __getattr__(self, name):
            return _Any()

    class Star:
        def __init__(self, context=None, *a, **k):
            self.context = context

    mods = {n: types.ModuleType(n) for n in ("astrbot", "astrbot.api", "astrbot.api.event", "astrbot.api.star")}
    mods["astrbot.api"].logger = logging.getLogger("astrbot")
    mods["astrbot.api.event"].AstrMessageEvent = object
    mods["astrbot.api.event"].filter = _Filter()
    mods["astrbot.api.star"].Context = object
    mods["astrbot.api.star"].Star = Star
    mods["astrbot.api.star"].register = lambda *a, **k: (lambda c: c)
    mods["astrbot"].api = mods["astrbot.api"]
    sys.modules.update(mods)


def _plugin(**cfg):
    _fake_astrbot()
    import main as _main
    d = tempfile.mkdtemp()
    conf = {"feature_level": "完整", "self_file": str(Path(d) / "self.md"), "auto_backup": False, "panel_enabled": False}
    conf.update(cfg)
    P = _main.SelfBlockPlugin(None, conf)
    P._bg_llm_ok = lambda: True
    return P


def _close(P):
    try:
        P.rt.close()
    except Exception:
        pass


class _LLM:
    """假的后台模型：按编号回关系；bad 次数内回乱码。"""
    def __init__(self, bad=0, empty=False):
        self.calls, self.bad, self.empty = [], bad, empty

    def __call__(self, system, user, max_tokens=700, temperature=0.2, timeout=40):
        self.calls.append(user)
        if self.empty:
            return ""
        if self.bad > 0:
            self.bad -= 1
            return "我也不知道"
        items = []
        for line in user.split("\n"):
            i, _, t = line.partition(". ")
            rels = []
            if "住在杭州" in t:
                rels.append(["他", "住在", "杭州", True])
            if "住在上海" in t:
                rels.append(["他", "住在", "上海", True])
            if "小橘" in t:
                rels.append(["他", "养了", "小橘", False])
                rels.append(["他", "养了", "小黑", False])        # 编的：原文里没有
            if rels:
                items.append({"i": int(i), "relations": rels})
        return json.dumps({"items": items}, ensure_ascii=False)


def test_plugin_batch_and_backfill():
    P = _plugin()
    try:
        st, o = P.store, "u"
        ids = []
        for k, t in enumerate(["他住在杭州", "他养了一只猫叫小橘", "嗯", "他今天加班很累"] +
                              [f"他第{k}次说想去海边" for k in range(20)] + ["他搬家了，现在住在上海"]):
            mid = st.add(t, o)
            _set_time(st, mid, 1000.0 + k)
            ids.append(mid)
        llm = _LLM()
        P._chat_sync = llm
        assert P.graph_extract is True and P._SHARE["graph"] == 0.3
        r = P._graph_batch_sync(o, 10, True)
        assert r["sent"] == 9 and r["skipped"] == 1 and r["rels"] == 2 and not r["error"]   # 「嗯」太短不送
        assert len(llm.calls) == 1 and "0. 他住在杭州" in llm.calls[0]
        assert {x["dst"] for x in st.relations_of("他", o)} == {"杭州", "小橘"}             # 编的「小黑」没写进去
        rel = [x for x in st.relations_of("他", o) if x["dst"] == "杭州"][0]
        assert rel["memory_id"] == ids[0] and abs(rel["valid_at"] - 1000.0) < 1            # 挂在那条上、按那条的时间

        async def run():
            ps = []
            async for p in P._graph_backfill(o, 10):
                ps.append(p)
            return ps
        ps = asyncio.run(run())
        assert ps[-1]["end"] == "done" and ps[-1]["batches"] == 2 and ps[-1]["sent"] == 15
        assert st.graph_backlog(o)["left"] == 0 and o not in P._graph_busy
        cur = [x["dst"] for x in st.relations_of("他", o) if x["rel"] == "住在" and x["invalid_at"] is None]
        assert cur == ["上海"]                                                             # 后来的说法盖过以前的
        assert P._graph_batch_sync(o)["sent"] == 0                                         # 补完了不再送
    finally:
        _close(P)


def test_plugin_failures_stop_and_switch():
    P = _plugin()
    try:
        st, o = P.store, "u"
        for t in ["他住在杭州", "他养了一只猫叫小橘"]:
            st.add(t, o)
        P._chat_sync = _LLM(empty=True)                                    # 模型没回：不标看过
        r = P._graph_batch_sync(o)
        assert r["error"] == "no_llm" and st.graph_backlog(o)["left"] == 2
        llm = _LLM(bad=5)
        P._chat_sync = llm                                                 # 回的读不出：3 次以后放弃
        assert P._graph_batch_sync(o)["error"] == "bad_json"
        assert P._graph_batch_sync(o)["error"] == "bad_json"
        r = P._graph_batch_sync(o)
        assert r["gave_up"] == 2 and st.graph_backlog(o)["left"] == 0 and len(llm.calls) == 3
        st.graph_rescan(o)
        P._graph_busy.add(o)
        assert P._graph_batch_sync(o)["error"] == "busy"                   # 手动在补，后台那批让开
        P._graph_busy.discard(o)

        async def stop_first():
            P._chat_sync = _LLM()
            ps = []
            gen = P._graph_backfill(o, 1)
            async for p in gen:
                ps.append(p)
                P._graph_stop.add(o)                                        # 第一批做完就发「停」
            return ps
        ps = asyncio.run(stop_first())
        assert ps[-1]["end"] == "stopped" and ps[-1]["batches"] == 1 and st.graph_backlog(o)["left"] == 1
        P.graph_extract = False
        assert P._graph_batch_sync(o)["error"] == "off"
        P.graph_extract = True
        P.daily_llm_calls = 10
        P._llm_by["graph"] = 3                                             # 额度：10 × 30% = 3 次已经用完
        # v5.17.2.2 手动补用 graph 那 30%；后台自己补单独记账（graph_bg，10 × 7% → 至少 1 次）
        assert P._graph_batch_sync(o, manual=True)["error"] == "budget" and P._graph_budget_left() == 0
        P._llm_by["graph_bg"] = 1
        assert P._graph_batch_sync(o)["error"] == "budget"
    finally:
        _close(P)


def test_plugin_switch_off_extract_and_seen():
    P = _plugin(graph_extract=False)
    try:
        assert P.graph_extract is False
        out = json.dumps({"ops": [{"op": "ADD", "text": "他住在杭州", "kind": "semantic",
                                    "relations": [["他", "住在", "杭州", True]]}]}, ensure_ascii=False)
        P._chat_sync = lambda *a, **k: out
        P._extract_sync("u", [("他", "我住在杭州"), ("我", "杭州好呀")])
        assert P.store.relations_of("杭州", "u") == []                     # 关着：整理时也不写关系
    finally:
        _close(P)
    P = _plugin()
    try:
        out = json.dumps({"ops": [{"op": "ADD", "text": "他住在杭州", "kind": "semantic",
                                    "relations": [["他", "住在", "杭州", True]]},
                                   {"op": "ADD", "text": "他喜欢下雨天", "kind": "preference"}]}, ensure_ascii=False)
        P._chat_sync = lambda *a, **k: out
        P._extract_sync("u", [("他", "我住在杭州，我喜欢下雨天"), ("我", "杭州好呀")])
        assert [r["dst"] for r in P.store.relations_of("他", "u")] == ["杭州"]
        assert P.store.graph_backlog("u")["left"] == 0                      # 整理时找过关系的，补图谱不再送
    finally:
        _close(P)
