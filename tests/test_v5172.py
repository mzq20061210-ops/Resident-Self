"""v5.17.2 回归测试：记忆加深（原话存档 / 段摘要 / 事实挂回原话 / 冻结解冻 / 自动想起不加固）
和人设稳（每段注入 / 机检句式拦沈策风 / 看他的反应打分反思）。

跑法（在插件目录里）：python -m pytest tests/test_v5172.py -q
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
    try:
        P.store.close()
    except Exception:
        pass


def _store():
    d = tempfile.mkdtemp()
    return M["MemoryStore"](str(Path(d) / "m.db"))


def _vec(*xs):
    v = [0.0] * 8
    for i, x in enumerate(xs):
        v[i] = float(x)
    return v


# ─────────────────────────────── 原话存档
def test_segments_split_and_search():
    st = _store()
    t0 = time.time() - 3 * 3600
    a = st.seg_append("u", "他", "今天被领导骂了，说我方案写得烂", t0)
    b = st.seg_append("u", "我", "那个领导真不讲理，你方案我看过挺好的", t0 + 60)
    assert a and a == b                                  # 同一段
    c = st.seg_append("u", "他", "我想吃火锅", t0 + 2 * 3600)
    assert c != a                                        # 隔了两小时：新一段
    assert st.seg_append("guest:x", "他", "hi", t0) == 0  # 访客不存
    assert st.seg_append("u", "他", "   ", t0) == 0
    seg = st.seg_get(a, "u")
    assert seg["n"] == 2 and seg["text"].startswith("他：今天被领导骂了") and seg["closed"] == 1
    assert st.seg_get(a, "v") is None                    # 别人的看不到
    hits = st.seg_search("领导骂我", "u")
    assert hits and hits[0]["id"] == a
    assert not st.seg_search("领导骂我", "v")
    # 摘要：接着往后写，进全文索引
    assert st.seg_set_summary(c, "u", "他说想吃火锅，我们约了周末")
    assert st.seg_set_summary(c, "u", "他说想吃火锅，我们约了周末")      # 一样的不重复
    assert st.seg_get(c)["summary"] == "他说想吃火锅，我们约了周末"
    assert st.seg_search("约了周末", "u")[0]["id"] == c
    # 隐私打码
    d_ = st.seg_append("u", "他", "我手机号13812345678记一下", t0 + 2 * 3600 + 30)
    assert "13812345678" not in st.seg_get(d_)["text"]
    # 截一两行
    assert "领导" in st.seg_excerpt(seg, "领导")


def test_segment_vectors_and_purge():
    st = _store()
    now = time.time()
    a = st.seg_append("u", "他", "猫猫最近不爱吃饭", now - 10 * 86400)
    b = st.seg_append("u", "他", "周末去爬山了好累", now - 5 * 86400)
    st.seg_close_idle(1800)
    need = {r["id"] for r in st.seg_need_vec(10, "m1")}
    assert need == {a, b}
    assert st.seg_set_vec(a, _vec(1, 0, 0), "m1") and st.seg_set_vec(b, _vec(0, 1, 0), "m1")
    assert not st.seg_need_vec(10, "m1")
    # 按意思找：字面不沾边，向量很近
    hits = st.seg_search("小宝贝胃口", "u", _vec(0.9, 0.1, 0), model="m1")
    assert hits and hits[0]["id"] == a and hits[0]["_cos"] > 0.9
    # 记忆挂回原话；删段时挂着的清掉
    mid = st.add("他的猫最近不爱吃饭", "u")
    assert st.seg_link(mid, "u", "猫猫最近不爱吃饭", within_sec=30 * 86400) == a
    assert st.get(mid)["seg_id"] == a
    assert st.seg_purge(7, now) == 1                     # 10 天前那段删掉，5 天前的留着
    assert st.seg_get(a) is None and st.seg_get(b)
    assert st.get(mid)["seg_id"] is None
    assert st.seg_purge(0, now) == 0                     # 0 = 不删
    # 忘掉我
    st.forget("u")
    assert st.seg_get(b) is None and not st.seg_search("爬山", "u")


def test_extract_writes_summary_and_links():
    P = _plugin()
    try:
        o = "u"
        P._archive(o, "他", "我下周三要去北京出差，好烦", "s1")
        P._archive(o, "我", "去几天呀，记得带厚衣服", "s1")
        P._flush(False, 5)
        out = json.dumps({"ops": [{"op": "ADD", "text": "他下周三要去北京出差", "kind": "episodic", "weight": 0.5}],
                          "summary": "他说下周三去北京出差，有点烦"}, ensure_ascii=False)
        P._chat_sync = lambda *a, **k: out
        P._extract_sync(o, [("他", "我下周三要去北京出差，好烦"), ("我", "去几天呀，记得带厚衣服")])
        mid = [r for r in P.store.list_by(o, "", 5) if "北京" in r["text"]][0]["id"]
        m = P.store.get(mid)
        seg = P.store.seg_get(m["seg_id"], o)
        assert seg and "北京出差" in seg["text"] and seg["summary"] == "他说下周三去北京出差，有点烦"
        assert "整理时顺带" not in brain_sys(P)          # 提示词里写的是「最后再写一个 summary」
    finally:
        _close(P)


def brain_sys(P):
    import brain as _brain
    s = _brain.extract_system("他")
    assert "summary" in s
    return s


# ─────────────────────────────── 冻结 / 解冻 / 自动想起不加固
def test_freeze_thaw_and_no_auto_reinforce():
    P = _plugin(recall_threshold=0.0)
    try:
        st, o = P.store, "u"
        a = st.add("他喜欢吃楼下那家牛肉面", o, "preference", 0.6)
        b = st.add("他小时候在外婆家养过一只大黄狗", o, "episodic", 0.2)    # 已经淡到冻住了
        mood = st.mood_current(o)
        # 自动想起：没直接提到「大黄狗」，冻住的不出来
        txt = " ".join(x[3] for x in P._mind_items_sync("今天中午吃什么好呢，有点想吃面", o, mood))
        assert "大黄狗" not in txt
        # 直接提到了：照样想起
        items = P._mind_items_sync("你还记得大黄狗吗", o, mood)
        assert any("大黄狗" in x[3] for x in items)
        P._flush(False, 5)
        assert float(st.get(b)["importance"]) >= 0.45      # 真被问到：解冻回「有点模糊」
        # 只是沾边被放进去的（不是直接提到）：不加固
        imp0, n0 = float(st.get(a)["importance"]), int(st.get(a)["access_count"])
        P._mind_items_sync("中午吃什么", o, mood)
        P._flush(False, 5)
        assert float(st.get(a)["importance"]) == imp0 and int(st.get(a)["access_count"]) == n0
        # freeze_below=0：老做法
        st.touch([b])
        P.freeze_below = 0.0
        assert P.store.count_frozen(o, 0.3) == 0
    finally:
        _close(P)


def test_touch_thaw_rule():
    st = _store()
    a = st.add("一件快忘了的事", "u", "episodic", 0.2)
    st.touch([a])
    assert abs(float(st.get(a)["importance"]) - 0.22) < 1e-6      # 不解冻：照旧 +0.02
    st.touch([a], 0.3)
    assert abs(float(st.get(a)["importance"]) - 0.45) < 1e-6      # 解冻：回到 0.45
    st.touch([a], 0.3)
    assert abs(float(st.get(a)["importance"]) - 0.47) < 1e-6      # 已经不冻了：照旧 +0.02
    assert st.count_frozen("u", 0.3) == 0


# ─────────────────────────────── 人设：机检句式 / 每段注入 / 反应打分
def test_cliche_patterns():
    import persona as _p
    import style as _s
    bad = "他喉结滚动了一下，眸色一沉，低笑一声：「女人，你在玩火。」"
    hits = _p.cliche_hits(bad)
    assert "喉结滚动" in hits and "低笑一声" in hits and len(hits) <= 5
    assert not _p.cliche_hits("今天好累啊，想早点睡。你吃饭了没")
    t, h = _s.strip_banned("好呀。他喉结滚动了一下。那我们周末去吧！", [], True)
    assert t == "好呀。那我们周末去吧！" and h == ["喉结滚动"]
    t, h = _s.strip_banned("好呀，周末去吧", ["周末"], False)           # style.md 的禁用词也算
    assert t == "" and h == ["周末"]
    out, notes = _s.guard("嗯嗯。他眸色一沉。我在呢", banned=[], limit=0, level="轻", silence_ok=False,
                          one_line=False, cliche=True)
    assert out == "嗯嗯。我在呢" and any("套话" in n for n in notes)
    out, notes = _s.guard("他喉结滚动。眸色一沉。", banned=[], limit=0, level="轻", silence_ok=False,
                          one_line=False, cliche=True)
    assert out and "整条都是套话" in notes                               # 全中：照发（前面会先改写）
    out, _ = _s.guard("他喉结滚动。", banned=[], limit=0, level="轻", silence_ok=False, one_line=False)
    assert out == "他喉结滚动。"                                          # 不开就不管
    assert not _p.clean_rewrite("他低笑一声，说好")                      # 改写出来还是套路腔：不要


def test_fresh_segment_anchor():
    import persona as _p
    assert _p.anchor_due(1, 3, heavy=False, pull=False, drifted=False, fresh=True)
    assert not _p.anchor_due(1, 3, heavy=False, pull=False, drifted=False)


def test_react_score_and_reflect():
    import persona as _p
    assert _p.react_score("好油啊你")[0] == -1
    assert _p.react_score("？？")[0] == -1
    assert _p.react_score("说人话")[0] == -1
    assert _p.react_score("哈哈哈你好可爱")[0] == 1
    assert _p.react_score("今天下雨了")[0] == 0
    r = _p.parse_react('{"why":"太像霸总","next":"轻一点，像平时那样逗他"}')
    assert r == ("太像霸总", "轻一点，像平时那样逗他", "")
    r = _p.parse_react('{"why":"太像网文","next":"好好说","phrase":"眼尾泛红"}', "我眼尾泛红地看着你")
    assert r[2] == "眼尾泛红"
    r = _p.parse_react('{"why":"x","next":"好好说","phrase":"编出来的"}', "我眼尾泛红地看着你")
    assert r[2] == ""                                         # 原句里没有的不算
    assert _p.parse_react('{"why":"x","next":"他低笑一声"}') is None
    assert _p.parse_react("不是 JSON") is None
    assert "这次轻一点" in _p.react_line("太像霸总", "轻一点", "他")


class _Ev:
    def __init__(self, sender="u", msg=""):
        self.message_str = msg
        self._sender = sender

    def get_sender_id(self):
        return self._sender

    def get_group_id(self):
        return ""

    def get_message_type(self):
        return "private"

    @property
    def unified_msg_origin(self):
        return "qq:FriendMessage:" + self._sender


def test_react_flow_in_plugin():
    P = _plugin()
    try:
        o, s = "u", "sess"
        P._auto_feedback = lambda *a, **k: None
        calls = []

        def fake_chat(purpose, system, user, *a, **k):
            calls.append(purpose)
            return '{"why":"太像网文","next":"就像平时那样跟他说"}'
        P._chat_for = fake_chat
        P.rt.net.try_submit = lambda key, fn, *a: (fn(*a), True)[1]      # 测试里同步跑（返回非 None = 投进去了）
        # 差：一定补提醒、反思一次、一小时内不再反思
        P._last_reply[s] = (time.time(), "他喉结滚动，低笑一声")
        P._react(_Ev(), s, o, "好油啊")
        assert s in P._drifted and calls == ["react"]
        assert "就像平时那样跟他说" in P._react_note[s][1]
        P._last_reply[s] = (time.time(), "嗯")
        P._react(_Ev(), s, o, "人机")
        assert calls == ["react"]
        # 好：留作好例子，存库
        P._last_reply[s] = (time.time(), "那你先去洗澡，洗完我还在")
        P._react(_Ev(), s, o, "哈哈好乖")
        assert P._good_for(o) == ["那你先去洗澡，洗完我还在"]
        P._flush(False, 5)
        P._good_lines.clear()
        P._load_good_sync(o)
        assert P._good_for(o) == ["那你先去洗澡，洗完我还在"]
        # 太久以前的上一句不算；没有上一句不算
        P._last_reply[s] = (time.time() - 3600, "很久以前")
        P._react(_Ev(), s, o, "好油")
        assert P._react_n["bad"] == 2
        # 关
        P.react_reflect = "关"
        P._last_reply[s] = (time.time(), "x")
        P._react(_Ev(), s, o, "好油")
        assert P._react_n["bad"] == 2
    finally:
        _close(P)



def test_react_score_not_too_eager():
    import persona as _p
    for q in ("这电影我看不懂", "今天老板好怪", "又来了，下雨", "什么鬼天气", "好尬啊今天开会", "我没懂这道题"):
        assert _p.react_score(q)[0] == 0, q                  # 在说别的事
    for q in ("你好怪", "好尬", "没懂", "？？"):
        assert _p.react_score(q)[0] == -1 and not _p.react_score(q)[2], q
    assert _p.react_score("你说话好油")[:3:2] == (-1, True)
    assert _p.react_score("乖乖吃饭了")[0] == 0
    assert _p.react_score("哈哈哈哈")[0] == 1 and _p.react_score("哈哈哈今天老板被骂了")[0] == 0


def test_learn_bans():
    import persona as _p
    P = _plugin()
    try:
        P._text = "我叫小柚，说话软软的，常说「抱抱你」。"
        # 他很确定地嫌弃：一次就拦；模棱两可的：两次才拦
        assert P._ban_learn("眼尾泛红", "他嫌过", True)
        assert "眼尾泛红" in P._banned()
        assert not P._ban_learn("指腹摩挲着", "他嫌过", False) and "指腹摩挲着" not in P._banned()
        assert P._ban_learn("指腹摩挲着", "他嫌过", False) and "指腹摩挲着" in P._banned()
        # 设定里本来就有的、太短的不学
        assert not P._ban_learn("抱抱你", "他嫌过", True) and not P._ban_learn("你好", "x", True)
        # 拦起来：发出去前、记原话前都拿掉
        import style as _s
        t, h = _s.strip_banned("好呀。我眼尾泛红地看着你。那走吧", P._banned(), True)
        assert t == "好呀。那走吧" and h == ["眼尾泛红"]
        # 不拦：拿掉、以后也不学
        P._ban_ok.add("眼尾泛红")
        P._ban.pop("眼尾泛红")
        assert not P._ban_learn("眼尾泛红", "他嫌过", True)
        # 存库、跨重启
        P._ban_dirty = True
        P._ban_save()
        P._ban = None
        assert "指腹摩挲着" in P._banned() and "眼尾泛红" not in P._banned()
        # 30 天没再写：忘掉
        P._ban["指腹摩挲着"]["seen"] = time.time() - 31 * 86400
        assert P._ban_tidy() == 1 and "指腹摩挲着" not in P._banned()
        # 关了就不学、不拦学到的
        P._ban_learn("嗓音低哑地说", "x", True)
        P.cliche_learn = False
        assert "嗓音低哑地说" not in P._banned()
    finally:
        _close(P)


def test_learn_from_her_repeats():
    import persona as _p
    replies = [f"第{i}句。我轻轻咬着下唇看你，好呀" for i in range(6)] + ["今天好累", "你吃饭了吗"] * 8
    got = _p.repeated_narration(replies, 5, [])
    assert got and any("咬着下唇" in g for g in got)
    assert not _p.repeated_narration(["抱抱你呀"] * 10, 5, [])          # 不像动作描写的不学（口头禅归不复读管）
    assert not _p.repeated_narration(replies, 5, ["我轻轻咬着下唇看你"])  # 设定里写了的不学
    P = _plugin()
    try:
        P._her_all.extend(replies)
        assert P._ban_scan() == []                 # v5.17.2.4 自己扫出来的：第一次只记着
        got = P._ban_scan()                        # 下一次扫描还在，才拦
        assert got and any(g in P._banned() for g in got)
    finally:
        _close(P)


def test_react_teaches_phrase():
    P = _plugin()
    try:
        s, o = "sess", "u"
        P._auto_feedback = lambda *a, **k: None
        P._chat_for = lambda *a, **k: '{"why":"像网文","next":"好好说","phrase":"眼尾泛红"}'
        P.rt.net.try_submit = lambda key, fn, *a: fn(*a)
        P._last_reply[s] = (time.time(), "我眼尾泛红地看着你")
        P._react(_Ev(), s, o, "好油")
        assert "眼尾泛红" in P._banned()
    finally:
        _close(P)
