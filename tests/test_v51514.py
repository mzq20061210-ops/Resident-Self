"""v5.15.1.4 回归测试：面板图谱上「她刚想起的」会亮（_note_recall / recalled_since / dashboard.graph 的 lit）、
提到几次以上才看（graph.js 的 setMinN）。

跑法（在插件目录里）：python -m pytest tests/test_v51514.py -q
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



def test_note_recall_ring():
    P = _plugin()
    try:
        P._note_recall("u", [3, 5])
        P._note_recall("u", [5, "x"])          # 认不出的 id 整批不要
        P._note_recall("u", [])
        P._note_recall("", [1])
        got = P.recalled_since("u")
        assert set(got) == {3, 5} and got[5] >= got[3]
        lg = P._recall_log["u"]
        lg.appendleft((time.time() - 4000, [9]))   # 一个多小时以前的不算
        assert 9 not in P.recalled_since("u", 1800)
        for k in range(40):
            P._note_recall("u", [100 + k])
        assert len(P._recall_log["u"]) == 30       # 每人只留最近 30 次
        for k in range(320):
            P._note_recall(f"p{k}", [1])
        assert len(P._recall_log) <= 300           # 最多记 300 个人，旧的先丢
    finally:
        _close(P)


def test_graph_lit():
    P = _plugin()
    try:
        import dashboard as _dash
        st, o = P.store, "u"
        a = st.add("他养了一只猫叫小橘", o)
        b = st.add("他妈妈在老家", o)
        st.link(a, ["小橘"], o)
        st.link(b, ["妈妈", "老家"], o)
        st.relation_add("他", "养了", "小橘", o, a)
        st.relation_add("妈妈", "住在", "老家", o, b)
        g0 = _dash.graph(P, o)
        assert not any(n.get("lit") for n in g0["nodes"]) and not any(e.get("lit") for e in g0["edges"])
        P._note_recall(o, [a])
        g = _dash.graph(P, o)
        lit = {n["id"]: n.get("lit") for n in g["nodes"]}
        assert lit.get("小橘") and not lit.get("妈妈") and not lit.get("老家")
        assert lit.get("他")                         # 关系那头也跟着亮（光从这里飞过去）
        el = {(e["s"], e["t"]): e.get("lit") for e in g["edges"]}
        assert el[("他", "小橘")] and not el[("妈妈", "老家")]
        json.dumps(g, ensure_ascii=False)           # 面板拿得到（能转成 JSON）
        g2 = _dash.graph(P, "别人")
        assert not any(n.get("lit") for n in g2["nodes"])   # 按人分开
    finally:
        _close(P)


def test_graph_js_api():
    js = (ROOT / "views" / "panel" / "graph.js").read_text(encoding="utf-8")
    for k in ("setMinN", "litK", "drawComets", "recall:", "LIT_SEC", "n.cut"):
        assert k in js, k
    html = (ROOT / "views" / "panel" / "index.html").read_text(encoding="utf-8")
    assert 'id="g-min"' in html and "金色的是" in html
    app = (ROOT / "views" / "panel" / "app.js").read_text(encoding="utf-8")
    assert "GV.setMinN" in app and "setInterval(refreshGraph, 20000)" in app and "function countLine" in app
