"""v5.17.2.2 回归测试：向量不再偷偷换到插件接口、不认 dimensions 就去掉重试、404 不反复打；
后台补图谱失败往后退、没发出去不扣额度；压缩人设重启不重复；自检的记忆健康按发指令的人算。

跑法（在插件目录里）：python -m pytest tests/test_v51722.py -q
"""
import io
import json
import logging
import sys
import tempfile
import time
import urllib.error
from pathlib import Path

if "ROOT" not in globals():
    ROOT = Path(__file__).resolve().parents[1]

if "M" not in globals():
    sys.path.insert(0, str(ROOT))
    import store as _store        # noqa: E402
    M = dict(vars(_store))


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
    return P


def _close(P):
    try:
        P.rt.close()
    except Exception:
        pass
    try:
        P.store.close()
    except Exception:
        pass


def _http_err(code):
    return urllib.error.HTTPError("http://x/embeddings", code, "err", {}, io.BytesIO(b"{}"))


def test_embed_drops_dimensions_on_400():
    import common as _c
    calls = []

    def fake_post(url, key, payload, timeout):
        calls.append(dict(payload))
        if "dimensions" in payload:
            raise _http_err(400)
        return {"data": [{"embedding": [0.1] * 1024}]}
    old = _c.post_json
    _c.post_json = fake_post
    try:
        _c._NO_DIMS.clear()
        v = _c.embed("http://x/embeddings", "k", "BAAI/bge-m3", "你好", 512)
        assert len(v) == 1024 and len(calls) == 2 and "dimensions" not in calls[1]
        _c.embed("http://x/embeddings", "k", "BAAI/bge-m3", "再来", 512)
        assert len(calls) == 3 and "dimensions" not in calls[2]          # 记住了，不再先带一次
        # 别的错照样抛
        _c.post_json = lambda *a, **k: (_ for _ in ()).throw(_http_err(500))
        try:
            _c.embed("http://y/embeddings", "k", "m", "x", 512)
            assert False
        except urllib.error.HTTPError as e:
            assert e.code == 500
    finally:
        _c.post_json = old
        _c._NO_DIMS.clear()


class _Prov:
    def __init__(self):
        self.on = True

    def get_embedding(self, t):
        return [0.1, 0.2]


def test_emb_mode_sticks_to_astrbot_and_404_backs_off():
    P = _plugin(api_base="http://x/v1", api_key="k", embedding_provider="BAAI/bge-m3")
    try:
        prov = _Prov()
        P._astr_emb.provider = lambda: prov if prov.on else None
        P._astr_emb.signature = lambda: "astrbot:local:hash"
        assert P._emb_mode() == "astrbot"
        prov.on = False                                    # AstrBot 一时找不到（重载模型）
        assert P._emb_mode() == ""                         # 不偷偷换成插件接口
        # 从来没见过 AstrBot 的：才用插件接口；404 → 6 小时不再打
        P._astr_emb_seen = False
        assert P._emb_mode() == "plugin"
        import common as _c
        old = _c.embed
        _c.embed = lambda *a, **k: (_ for _ in ()).throw(_http_err(404))
        try:
            assert P._embed_sync("你好") is None
        finally:
            _c.embed = old
        assert P._plugin_emb_dead_until > time.time() + 5 * 3600
        assert P._emb_mode() == ""
    finally:
        _close(P)


def test_graph_bg_backoff_and_refund():
    P = _plugin()
    try:
        P._bg_llm_ok = lambda: True
        st, o = P.store, "u"
        for i in range(8):
            st.add(f"他的同事小王{i}号住在杭州", o)
        P._chat_for = lambda *a, **k: ""                  # 模型一直不回
        P._graph_job(o)
        assert P._graph_bg_fail == 1 and P._graph_bg_next > time.time() + 1700
        P._graph_job(o)
        assert P._graph_bg_next > time.time() + 3500       # 第二次：一小时
        P._graph_job(o)
        P._graph_job(o)
        assert P._graph_bg_fail == 0 and P._graph_bg_next > time.time() + 60   # 第四次：今天不补了（明天从头退避）
        # 成功一次就清零
        P._chat_for = lambda *a, **k: json.dumps({"items": []})
        P._graph_bg_next = 0
        P._graph_job(o)
        # 后台单独记账
        assert "graph_bg" in P._SHARE and P._SHARE["graph_bg"] < P._SHARE["graph"]
        # 没发出去：退额度
        P._llm_used, P._llm_by = 5, {"graph_bg": 3}
        P._llm_refund("graph_bg")
        assert P._llm_used == 4 and P._llm_by["graph_bg"] == 2
    finally:
        _close(P)


def test_chat_sync_refunds_when_not_sent():
    P = _plugin()
    try:
        P._bg_mode = lambda: "astrbot"
        P._astr_chat.chat_sync = lambda *a, **k: None        # 还没拿到事件循环
        u0 = P._llm_used
        assert P._chat_sync("s", "u") == ""
        assert P._llm_used == u0
        P._astr_chat.chat_sync = lambda *a, **k: (_ for _ in ()).throw(TimeoutError())
        assert P._chat_sync("s", "u") == "" and P._llm_used == u0 + 1 and P._bg_fail_streak == 1
    finally:
        _close(P)


def test_compress_once_across_restart():
    P = _plugin()
    try:
        P._call_zhipu = lambda t: "压好了"
        P._summarize_job("h1", "一大段人设")
        P._flush(False, 5)
        assert P.store.state_get("compressed:h1", "")
    finally:
        _close(P)


def test_selfcheck_health_uses_sender():
    P = _plugin()
    try:
        P.store.add("他喜欢猫", "u1")
        P.store.add("他喜欢狗", "u1")
        P._sc_owner = "u1"
        out = P._self_check_sync()
        line = [l for l in out.split("\n") if "记忆健康" in l][0]
        assert "总 2" in line
    finally:
        _close(P)



def test_extract_failure_keeps_conversation():
    P = _plugin()
    try:
        P._bg_llm_ok = lambda: True
        o = "u"
        talk = [("他", "我下周三要去北京出差，好烦"), ("我", "去几天呀"), ("他", "要去五天，住在朝阳那边"), ("我", "好")]
        for w, t in talk:
            P._remember_turn(o, w, t)
        calls = []
        P._chat_for = lambda *a, **k: (calls.append(1), "")[1]          # 模型超时 / 没回
        P._extract_busy.add(o)
        P._extract_reset(o)
        P._extract_job(o, list(talk))
        assert P._extract_back.get(o) and not P._convo.get(o)           # 先放着
        P._remember_turn(o, "他", "对了我养了只猫")                        # 下一句来了：接回去
        assert [t for _, t in P._convo[o]][:4] == [t for _, t in talk] and P._convo[o][-1][1] == "对了我养了只猫"
        assert P._salient_n[o] >= 1
        # 连着失败超过 3 次就放弃
        for _ in range(3):
            P._extract_job(o, list(talk))
            P._extract_back.pop(o, None)
        assert o not in P._extract_back and o not in P._extract_fails
        # 成功一次就清零
        out = json.dumps({"ops": [{"op": "ADD", "text": "他下周三要去北京出差", "kind": "episodic"}]}, ensure_ascii=False)
        P._chat_for = lambda *a, **k: out
        P._extract_fails[o] = 2
        P._extract_job(o, list(talk))
        assert o not in P._extract_fails and o not in P._extract_back
        assert any("北京" in m["text"] for m in P.store.list_by(o, "", 5))
    finally:
        _close(P)
