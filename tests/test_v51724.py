"""v5.17.2.4 回归测试：全面审查修的那些（误判、/忘掉我、跨人、存储、回忆）。

跑法（在插件目录里）：python -m pytest tests/test_v51724.py -q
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
    return _main.SelfBlockPlugin(None, conf)


def _close(P):
    for f in (lambda: P.rt.close(), lambda: P.store.close()):
        try:
            f()
        except Exception:
            pass


def _store():
    return M["MemoryStore"](str(Path(tempfile.mkdtemp()) / "m.db"))


class _Ev:
    def __init__(self, sender="u", msg=""):
        self.message_str = msg
        self._s = sender
        self.unified_msg_origin = "qq:FriendMessage:" + sender

    def get_sender_id(self):
        return self._s

    def get_group_id(self):
        return ""

    def get_message_type(self):
        return "private"


def test_react_score_everyday_chat_not_flagged():
    import persona as _p
    for q in ("今天的炒饭好油腻", "这个奶茶好油", "我在打人机", "人机对战好无聊", "你变了吗？头像换了", "霸总短剧好上头",
              "我在看沈策那本书", "土味情话来一个", "鸡皮疙瘩起来了好冷", "我正常点下班了", "说人话就是我饿了",
              "今天好官方啊那个发布会", "这电影我看不懂", "今天老板好怪", "什么鬼天气", "你家猫好可爱"):
        assert _p.react_score(q)[0] == 0, q
    for q in ("好油", "你说话好油腻", "人机", "说人话", "不像你", "你这回答好官方", "别演了", "你好怪", "？？"):
        assert _p.react_score(q)[0] == -1, q


def test_narration_and_crisis_and_bye():
    import persona as _p
    import heart as _h
    calm = ["别急，先深呼吸一下，慢慢说", "先深呼吸一下嘛，我在呢", "累了就深呼吸一下，喝口水", "深呼吸一下，没事的",
            "你先深呼吸一下好不好"] * 2
    assert _p.repeated_narration(calm, 5, []) == []
    assert _p.repeated_narration([f"第{i}句。我眼尾泛红地看着你，好呀" for i in range(6)], 5, [])

    def kinds(q):
        return [k[-1] if isinstance(k, tuple) else k for k in _h.appraise_ex(q, None, 0.0, "他")]
    for q in ("今天热得想死", "作业多到想死", "我想死了想吃火锅", "这个跳楼价太香了"):
        assert "crisis" not in kinds(q), q
    for q in ("我不想活了", "我想死"):
        assert "crisis" in kinds(q), q
    assert "warm" not in kinds("我好想吃火锅") and "warm" in kinds("好想你")
    assert not _p.is_farewell("下了一天的雨") and not _p.is_farewell("下了班去吃火锅") and _p.is_farewell("我下了")


def test_text_utils():
    import textutil as _t
    import days as _d
    import style as _s
    assert _t.mask_private("我的邮箱是abc@qq.com记一下") == "我的邮箱是[邮箱]记一下"
    now = time.time()
    assert abs(_t.parse_due("三个半小时后", now) - now - 3.5 * 3600) < 2
    assert abs(_t.parse_due("1个半小时后", now) - now - 1.5 * 3600) < 2
    assert abs(_t.parse_due("半小时后", now) - now - 1800) < 2
    assert _d.parse_lunar("农历腊月二十三")[2] == 23
    sd = _d.split_day("妈妈生日 农历八月二十一")
    assert sd["d"] == 21 and sd["name"] == "妈妈生日"
    import datetime as _dt
    # 2026 年七夕是 8 月 19 日
    hit = _d.festival_soon(_dt.date(2026, 8, 18), 2)
    assert hit and "七夕" in hit[1]
    out, _ = _s.guard("到家了随时告诉我哦。路上小心~", banned=[], limit=0, level="轻", silence_ok=False, one_line=False)
    assert "随时告诉我" in out


def test_seg_search_many_users():
    st = _store()
    t0 = time.time() - 3600
    for i in range(60):
        st.seg_append("other", "他", f"公司加班{i}号又要加班到很晚", t0 + i * 4000)
    me = st.seg_append("me", "他", "今天又去公司加班到很晚，好累", t0)
    hits = st.seg_search("公司加班", "me")
    assert hits and hits[0]["id"] == me


def test_history_does_not_cross_owner():
    st = _store()
    a = st.add("他住在北京", "v")
    b = st.add("他住在上海", "u")
    c = st._conn()
    try:
        c.execute("UPDATE memories SET superseded_by=?, invalid_at=? WHERE id=?", (b, time.time(), a))
        c.commit()
    finally:
        c.close()
    assert st.history(b) == []


def test_touch_does_not_lower_and_update_merge_undo():
    st = _store()
    a = st.add("一件挺重要的事", "u", "episodic", 0.69)
    st.touch([a])
    assert float(st.get(a)["importance"]) >= 0.69
    old = st.add("他喜欢喝咖啡", "u", "preference")
    other = st.add("他现在只喝茶", "u", "preference")
    st.apply_ops([{"op": "UPDATE", "id": old, "text": "他现在只喝茶"}], "u")
    j = st.last_journal
    st.undo_extract("u", j)
    assert st.get(other) is not None                       # 原来就有的那条没被删
    assert st.get(old)["invalid_at"] is None               # 旧说法恢复了


def test_vec_maintain_removes_orphans_and_trash_by_delete_time():
    st = _store()
    c = st._conn()
    try:
        c.execute("INSERT INTO vec_index (memory_id, owner, dims, cluster, scale, q8) VALUES (99999, 'u', 8, -1, 0.01, ?)",
                  (b"\x01" * 8,))
        c.commit()
    finally:
        c.close()
    r = st.vec_maintain()
    c = st._conn()
    try:
        assert c.execute("SELECT COUNT(*) FROM vec_index WHERE memory_id=99999").fetchone()[0] == 0
    finally:
        c.close()
    assert r["removed"] == 1
    m = st.add("很久以前记下的事", "u")
    c = st._conn()
    try:
        c.execute("UPDATE memories SET created_at=? WHERE id=?", (time.time() - 90 * 86400, m))
        c.commit()
    finally:
        c.close()
    st.delete(m, "u")
    assert st.get_any(m)["deleted_at"] if hasattr(st, "get_any") else True
    r = st.slim("u", vacuum=False)
    assert r["purged"] == 0                                # 今天才删的：回收站还留着


def test_forget_clears_pending_and_blocks_late_extract():
    P = _plugin()
    try:
        P._bg_llm_ok = lambda: True
        o = "u"
        P._extract_back[o] = [("他", "我住在杭州西湖区"), ("我", "好呀")]
        P._good_lines[o] = __import__("collections").deque(["好呀"], maxlen=8)
        P.store.state_set("good_lines:" + o, '["好呀"]')
        t0 = time.time() - 1
        P._forget_sync(_Ev(o), False)
        assert o not in P._extract_back and o not in P._good_lines
        assert not P.store.state_get("good_lines:" + o, "")
        P._remember_turn(o, "他", "今天好累")
        assert [t for _, t in P._convo[o]] == ["今天好累"]
        out = json.dumps({"ops": [{"op": "ADD", "text": "他住在杭州西湖区", "kind": "semantic"}]}, ensure_ascii=False)
        P._chat_for = lambda *a, **k: out
        r = P._extract_sync(o, [("他", "我住在杭州西湖区")], t0)       # 删之前就开始的整理
        assert r.get("skipped") == "forgotten" and not P.store.list_by(o, "", 5)
    finally:
        _close(P)


def test_recall_from_archive_with_empty_memory_and_no_repeat():
    P = _plugin()
    try:
        o = "u"
        P.store.seg_append(o, "他", "上周我骑车摔了一跤，膝盖破了", time.time() - 5 * 86400)
        P.store.seg_close_idle(60)
        mood = P.store.mood_current(o)
        items = P._mind_items_sync("你还记得我骑车摔跤那次吗", o, mood)
        assert any("骑车" in x[3] or "膝盖" in x[3] for x in items)
        # 不复读：连着几轮同一条，不会变成隔一轮放一次
        P.store.add("他养了一只猫叫小橘", o)
        seen = []
        for _ in range(4):
            its = P._mind_items_sync("最近家里的宠物还好吗", o, mood)
            seen.append(any("小橘" in x[3] for x in its))
        assert seen.count(True) <= 1
    finally:
        _close(P)
