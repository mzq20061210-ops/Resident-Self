"""v5.9.1 回归测试：近义表、绕弯说法、错别字、单字不算证据、相对截断、钩子词、导入导出、老库迁移、评测门禁。

跑法（在插件目录里）：python -m pytest tests/test_v591.py -q
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

if "M" not in globals():          # 正常跑：把插件目录放进 path，模块按顶层导入（插件里都有这条退路）
    sys.path.insert(0, str(ROOT))
    import brain as _brain        # noqa: E402
    import evals as _evals        # noqa: E402
    import store as _store        # noqa: E402
    import textutil as _tu        # noqa: E402
    M = {}
    for _m in (_tu, _store, _brain, _evals):
        M.update(vars(_m))


def _st(name="t"):
    fp = os.path.join(tempfile.mkdtemp(), name + ".db")
    return M["MemoryStore"](fp)


def _ids(hits):
    return [h["text"] for h in hits]


def test_syn_probes():
    sp = M["syn_probes"]
    assert "失眠" in sp("昨晚又没睡好")
    assert "妈妈" in sp("我妈又催我回家了")
    assert "iphone" in sp("苹果手机好用吗")
    assert sp("早安") == [] and sp("你在干嘛") == []
    assert "猫猫" in sp("猫咪今天好乖") and sp("猫") == []    # 单个「猫」不当触发词


def test_synonym_route_and_no_single_char():
    s = _st()
    s.add("他经常失眠，有时凌晨三点才睡着", "u", "habit", 0.55)
    s.add("他想换工作，在这里干得好累", "u", "episodic", 0.5)
    s.add("他不吃香菜", "u", "preference", 0.6)
    s.add("他喜欢吃火锅", "u", "preference", 0.5)
    s.add("他周末喜欢睡到中午", "u", "habit", 0.5)
    kw = dict(min_rel=0.4, diverse=True, rel_cut=0.8)
    assert "失眠" in _ids(s.search("昨晚又没睡好", "u", 3, **kw))[0]
    assert "换工作" in _ids(s.search("今天去面试了", "u", 3, **kw))[0]
    assert s.search("你在干嘛", "u", 3, **kw) == []          # 只碰上一个「干」
    assert s.search("中午吃什么好呢", "u", 3, **kw) == []    # 只碰上一个「吃」
    assert "睡到中午" in _ids(s.search("睡到中午好舒服", "u", 3, **kw))[0]   # 「睡」不在单字黑名单里


def test_detour_graph_and_fallback():
    s = _st()
    m1 = s.add("他住在长沙", "u", "semantic", 0.6)
    s.link(m1, ["长沙"], "u")
    s.relation_add("他", "住在", "长沙", "u", m1, True)
    m2 = s.add("周组长经常临时改需求，他很烦", "u", "episodic", 0.5)
    s.link(m2, ["周组长"], "u")
    s.relation_add("他", "组长是", "周组长", "u", m2, True)
    m3 = s.add("小橘最近老吐，他要带它去宠物医院", "u", "episodic", 0.5)
    m4 = s.add("他养了一只橘猫叫小橘", "u", "semantic", 0.6)
    s.link(m3, ["小橘"], "u")
    s.link(m4, ["小橘"], "u")
    kw = dict(min_rel=0.4, diverse=True, rel_cut=0.8)
    assert "长沙" in _ids(s.search("我住的地方下大雨了", "u", 3, **kw))[0]
    assert "周组长" in _ids(s.search("我领导今天又发神经", "u", 3, **kw))[0]
    got = _ids(s.search("前几天猫的事吓死我了", "u", 3, **kw))
    assert any("老吐" in t for t in got)                         # 没有「养的猫是」关系：写着猫的 → 小橘 → 小橘的事
    s2 = _st("t2")
    s2.add("他搬家到了杭州西湖区", "u", "semantic", 0.6)        # 图谱里没有住在哪：按常见写法找
    assert "搬家" in _ids(s2.search("我住的地方附近有家好吃的", "u", 3, **kw))[0]


def test_typo_function_char():
    s = _st()
    m = s.add("他小时候养过一只叫旺财的土狗", "u", "semantic", 0.5)
    s.link(m, ["旺财"], "u")
    assert _ids(s.search("梦到旺才了", "u", 3, min_rel=0.4))
    assert s._typo_entities(s._conn(), "u", "旺在吗") is not None


def test_rel_cut():
    s = _st()
    for t in ("小橘最近胖了，他在给它控制饭量", "他养了一只橘猫叫小橘", "他妹妹考研过线了"):
        mid = s.add(t, "u", "episodic", 0.5)
        if "小橘" in t:
            s.link(mid, ["小橘"], "u")
    a = s.search("小橘最近胖了", "u", 3, min_rel=0.4, rel_cut=0.0)
    b = s.search("小橘最近胖了", "u", 3, min_rel=0.4, rel_cut=0.8)
    assert len(b) <= len(a) and b[0]["id"] == a[0]["id"]
    assert all(h["_score"] >= 0.8 * b[0]["_score"] for h in b)
    assert "_direct" in b[0]


def test_hooks_write_search_export_import():
    s = _st()
    mid = s.add("他在减肥，晚上不吃主食", "u", "habit", 0.5)
    assert s.set_hooks(mid, "体重、瘦了、轻了，称", "u")
    assert s.get(mid)["hooks"] == "体重,瘦了,轻了,称"
    s.set_hooks(mid, ["沙拉", "体重"], "u", append=True)
    assert s.get(mid)["hooks"] == "体重,瘦了,轻了,称,沙拉"
    assert "减肥" in _ids(s.search("称了一下轻了两斤", "u", 3, min_rel=0.4))[0]
    assert "减肥" in _ids(s.search("晚饭只吃了沙拉", "u", 3, min_rel=0.4))[0]
    data = s.export_all("u")
    s2 = _st("t2")
    s2.import_all(data, "u")
    assert s2.search("轻了两斤", "u", 3, min_rel=0.4)


def test_parse_and_apply_hooks():
    raw = json.dumps({"ops": [{"op": "ADD", "text": "他每周六打羽毛球", "kind": "habit",
                               "hooks": ["打球", "约球", "羽毛球", "球拍"]}]}, ensure_ascii=False)
    ops = M["parse_ops"](raw, [])
    assert ops[0]["hooks"] == ["打球", "约球", "羽毛球", "球拍"]
    s = _st()
    s.apply_ops(ops, "u")
    m = s.search("周六约了球", "u", 3, min_rel=0.4)
    assert m and "羽毛球" in m[0]["text"]
    assert "羽毛球" not in s.get(m[0]["id"])["hooks"].split(",")   # 记忆里本来就有的词不重复存
    assert "hooks" in M["EXTRACT_SYSTEM"]


def test_old_db_migrates():
    import sqlite3
    fp = os.path.join(tempfile.mkdtemp(), "old.db")
    s = M["MemoryStore"](fp)
    s.add("他喜欢蓝色", "u", "preference", 0.5)
    s.close()
    c = sqlite3.connect(fp)
    cols = [r[1] for r in c.execute("PRAGMA table_info(memories)")]
    c.close()
    assert "hooks" in cols


def test_eval_gates():
    res = M["run_default"](M["MemoryStore"], tempfile.mkdtemp(), 3, 0.4, True, True, 100, 0.8)
    assert set(res) == {"主题集", "留出题", "日常集", "冻结集"}
    assert res["主题集"]["hit"] >= 0.98 and res["主题集"]["false_inject"] == 0
    assert res["留出题"]["hit"] >= 0.95 and res["留出题"]["false_inject"] == 0
    assert res["日常集"]["hit"] >= 0.9 and res["日常集"]["false_inject"] <= 0.1
    assert res["冻结集"]["hit"] >= 0.85 and res["冻结集"]["false_inject"] == 0
    assert res["主题集"]["noise"] <= 0.22


if __name__ == "__main__":
    n = 0
    for k, f in list(globals().items()):
        if k.startswith("test_") and callable(f):
            f()
            n += 1
    print(f"{n} 个都过了")
