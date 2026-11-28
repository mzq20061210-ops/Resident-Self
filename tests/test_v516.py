"""v5.16 回归测试：后台面板的实时脑图（只看现在，不回放）。
她用到哪块记忆就记一笔（只在内存里、只记编号）；面板按编号现取原文，删了的给 None。

跑法（在插件目录里）：python -m pytest tests/test_v516.py -q
"""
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
    import store as _store        # noqa: E402
    M = dict(vars(_store))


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




def _regions(P, owner="u"):
    return [e["region"] for e in P.brain_since(owner, 0)]


def test_trace_in_memory_only():
    P = _plugin()
    try:
        P._trace("u", "听", n=5)
        P._trace("u", "想起", ["m1", "m2"], 2, "翻深一点")
        P._trace("guest:x", "听")                     # 访客不记
        P._trace("*", "记下", n=3, tag="淡忘")          # 不分人的：谁的脑图都看得到
        evs = P.brain_since("u", 0)
        assert [e["region"] for e in evs] == ["听", "想起", "记下"]
        assert evs[1]["refs"] == "m1,m2" and evs[1]["tag"] == "翻深一点"
        assert P.brain_since("u", evs[1]["ts"])[-1]["region"] == "记下"   # since 之后的
        assert P.brain_since("guest:x", 0) == [e for e in P.brain_since("guest:x", 0) if e["region"] == "记下"]
        c = P.store._conn()
        try:
            names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        finally:
            c.close()
        assert "brain_trace" not in names                  # 不进库
        P._brain_log["u"][0]["ts"] = time.time() - 4000   # 一小时以前的不给
        assert "听" not in _regions(P)
        for k in range(450):
            P._trace("u", "听")
        assert len(P._brain_log["u"]) == 400               # 每人最多 400 笔
        P.brain_forget("u")
        assert _regions(P) == ["记下"]
        P.brain_map = False
        P._trace("u", "听")
        assert _regions(P) == ["记下"]                      # 关了不记
    finally:
        _close(P)


def test_real_turn_marks():
    P = _plugin()
    try:
        st, o = P.store, "u"
        a = st.add("他养了一只猫叫小橘，最近不爱吃饭", o)
        st.link(a, ["小橘"], o)
        st.add("他对芒果过敏", o, "taboo", 0.8)
        pid = st.promise_add("周六陪他去看电影", o, time.time() + 3600)
        assert _regions(P).count("记下") == 2               # 写进库的那两条
        mood = st.mood_current(o)
        P._mind_items_sync("小橘最近怎么样了", o, mood)
        rs = _regions(P)
        assert "想起" in rs and "关于他" in rs and "约定" in rs
        ev = [e for e in P.brain_since(o, 0) if e["region"] == "约定"][-1]
        assert ev["refs"] == f"p{pid}"
        n0 = len(P.brain_since(o, 0))
        P._mind_items_sync("小橘还好吗", o, mood, dry=True)  # /预览 不记
        assert len(P.brain_since(o, 0)) == n0
        P._heart_feel(o, "我今天被老板骂了好难过")
        assert [e for e in P.brain_since(o, 0) if e["region"] == "心"]
    finally:
        _close(P)


def test_dashboard_brain():
    P = _plugin()
    try:
        import dashboard as _dash
        st, o = P.store, "u"
        a = st.add("他养了一只猫叫小橘", o)
        b = st.add("他喜欢下雨天", o, "preference")
        st.add_reflection("他累的时候只想有人陪", [a, b], o)
        P._note_recall(o, [a, b])
        g = _dash.brain(P, o)
        rs = {p["k"]: p["kind"] for p in g["points"]}
        assert rs[f"m{a}"] == "episodic" and rs[f"m{b}"] == "preference" and "reflection" in rs.values()
        ev = [e for e in g["events"] if e["r"] == "想起"][-1]
        assert {it["k"]: it["t"] for it in ev["items"]} == {f"m{a}": "他养了一只猫叫小橘", f"m{b}": "他喜欢下雨天"}
        st.delete(a, o) if hasattr(st, "delete") else st.soft_delete(a, o)
        ev2 = [e for e in _dash.brain_events(P, o, 0)["events"] if e["r"] == "想起"][-1]
        assert {it["k"]: it["t"] for it in ev2["items"]}[f"m{a}"] is None    # 删了的：页面写「已删除」
        json.dumps(g, ensure_ascii=False)
        h = _dash.make_handlers(P, query=lambda k, d="": {"owner": o, "since": "0"}.get(k, d))
        assert "brain" in h and "brain_events" in h and "brain_day" not in h   # 不做回放
        assert not any(e for e in _dash.brain_events(P, "别人", 0)["events"] if e["r"] == "想起")
    finally:
        _close(P)


def test_brain_node_and_links():
    P = _plugin()
    try:
        import dashboard as _dash
        st, o = P.store, "u"
        a = st.add("他养了一只猫叫小橘", o)
        st.link(a, ["小橘", "妈妈"], o)
        st.relation_add("妈妈", "喂过", "小橘", o, a)
        pid = st.promise_add("周六陪他去看电影", o, time.time() + 3600)
        g = _dash.brain(P, o)
        ks = {p["k"] for p in g["points"]}
        assert f"m{a}" in ks and f"p{pid}" in ks and any(k.startswith("e") for k in ks)
        kinds = {l["kind"] for l in g["links"]}
        assert "rel" in kinds and "ment" in kinds
        assert g["stats"]["memories"] >= 1 and g["stats"]["relations"] == 1 and g["stats"]["promises"] == 1
        d = _dash.brain_node(P, o, f"m{a}")
        assert d["ok"] and d["type"] == "memory" and d["text"] == "他养了一只猫叫小橘"
        assert set(d["entities"]) >= {"小橘", "妈妈"} and d["relations"][0]["rel"] == "喂过"
        cv = d["curve"]
        assert cv[0][0] == 0 and cv[-1][0] == 60 and all(cv[i][1] >= cv[i + 1][1] for i in range(len(cv) - 1))   # 只会往下淡
        e = next(p["k"] for p in g["points"] if p["k"].startswith("e") and p["t"] == "小橘")
        de = _dash.brain_node(P, o, e)
        assert de["ok"] and de["type"] == "entity" and de["memories"]
        dp = _dash.brain_node(P, o, f"p{pid}")
        assert dp["ok"] and dp["status"] == "没兑现"
        assert not _dash.brain_node(P, "别人", f"m{a}")["ok"]                   # 不是这个人的读不到
        assert not _dash.brain_node(P, o, "x1")["ok"] and not _dash.brain_node(P, o, "m")["ok"]
        st.delete(a, o)
        assert _dash.brain_node(P, o, f"m{a}").get("gone")
        h = _dash.make_handlers(P, query=lambda k, d="": {"owner": o, "k": f"p{pid}"}.get(k, d))
        assert "brain_node" in h
    finally:
        _close(P)


def test_panel_files():
    js = (ROOT / "views" / "panel" / "brain.js").read_text(encoding="utf-8")
    for k in ("SBBrain", "REGIONS", "TRACE", "setData", "push", "warm", "demoRecall", "BigFatFish"):
        assert k in js, k
    assert "不做回放" in js and "replay" not in js.lower()
    html = (ROOT / "views" / "panel" / "index.html").read_text(encoding="utf-8")
    for k in ('id="brain"', 'src="./brain.js"', 'id="b-evlist"', 'id="b-legend"', 'data-btab="recall"', 'data-btab="curve"'):
        assert k in html, k
    assert "回放" in html                      # 只出现在「不回放」的说明里
    assert "回放哪一天" not in html
    app = (ROOT / "views" / "panel" / "app.js").read_text(encoding="utf-8")
    assert "loadBrain(owner)" in app and "brain_events" in app and "brain_node" in app and "brain_day" not in app
    cs = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    assert cs["brain_map"]["default"] is True and "不做回放" in cs["brain_map"]["hint"]
