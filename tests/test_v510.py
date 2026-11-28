"""v5.10 回归测试：她的一天（作息、她今天说过的、life.md）、日期写错、自动分类、自动瘦身。

跑法（在插件目录里）：python -m pytest tests/test_v510.py -q
"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

if "M" not in globals():
    sys.path.insert(0, str(ROOT))
    import life as _life          # noqa: E402
    import store as _store        # noqa: E402
    import textutil as _tu        # noqa: E402
    M = {}
    for _m in (_tu, _store, _life):
        M.update(vars(_m))


def _t(y, mo, d, h, mi=0):
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


def test_plan_stable_within_day_and_changes_across_days():
    prof = M["PROFILES"]["学生"]
    a = M["plan_for"](_t(2026, 11, 26, 9), prof)
    b = M["plan_for"](_t(2026, 11, 26, 21), prof)
    assert a == b                                            # 同一天怎么问都一样
    days = {tuple(M["plan_for"](_t(2026, 11, d, 9), prof)) for d in range(23, 28)}
    assert len(days) > 1                                     # 每天不一样
    assert M["plan_for"](_t(2026, 11, 27, 2), prof) == a     # 凌晨 2 点还算前一天
    sat = M["plan_for"](_t(2026, 11, 28, 9), prof)
    assert sat[0][1] > a[0][1]                               # 周末睡得晚


def test_reroll_only_today():
    L = M["Life"]()
    prof = M["PROFILES"]["上班族"]
    now = _t(2026, 11, 26, 15)
    before = L.timeline(now, prof)
    changed = False
    for k in range(5):
        L.reroll(now + k)
        if L.timeline(now, prof) != before:
            changed = True
            break
    assert changed
    L.lines(_t(2026, 11, 27, 15), prof)
    assert L.salt == ""                                      # 第二天回到默认


def test_said_now():
    s = M["said_now"]
    assert ("doing", "追剧") in s("我在追剧呢，你要不要一起看")
    assert ("doing", "洗完澡") in s("我刚洗完澡~")
    assert ("place", "在图书馆写作业") in s("我现在在图书馆写作业")
    assert ("ate", "午饭吃了牛肉面") in s("我午饭吃的牛肉面，超好吃")
    for no in ("我在想你呀", "你在干嘛呀？", "如果我在上课你会怎么办", "我待会要去上课", "我在上课吗"):
        assert s(no) == [], no


def test_lines_prefer_what_she_said():
    L = M["Life"]()
    prof = M["PROFILES"]["学生"]
    now = _t(2026, 11, 26, 15)
    L.observe("我在追剧呢。我午饭吃的牛肉面", now)
    ln = L.lines(now + 1800, prof, asked=True)
    assert "在追剧" in ln[0] and "别说成别的事" in ln[0]
    assert any("牛肉面" in x for x in ln)
    ln = L.lines(now + 3 * 3600, prof, asked=True)          # 两小时以后回到作息，吃了什么还记着
    assert "这会儿" in ln[0] and any("牛肉面" in x for x in ln)
    assert all("牛肉面" not in x for x in L.lines(_t(2026, 11, 27, 12), prof))   # 第二天清掉
    night = M["Life"]().lines(_t(2026, 11, 26, 3), prof)
    assert "本来在睡觉" in night[0]                          # 深夜还在聊，不会说自己在睡觉


def test_life_md_and_profile_guess():
    raw = "[工作日]\n7:30 起床\n8:00-12:00 上课 / 自习\n12:00 吃午饭\n[周末]\n10:00 起床\n11:00-24:00 追剧/逛街\n"
    p = M["parse_life"](raw)
    assert p["work"][0] == ("0:00", "7:30", ("在睡觉",))
    assert p["work"][2] == ("8:00", "12:00", ("上课", "自习"))
    assert p["work"][3][1] == "24:00"
    assert p["rest"][-1] == ("11:00", "24:00", ("追剧", "逛街"))
    assert M["parse_life"]("乱写的\n没有时间") == {}
    g = M["guess_profile"]
    assert g("我是大二学生，住宿舍") == "学生"
    assert g("我在一家公司上班，是设计师") == "上班族"
    assert g("我叫小柚") == "宅家"


def test_asked_about_her():
    a = M["asked_about_her"]
    assert a("宝宝你在干嘛") and a("吃饭了吗") and a("下班了没") and not a("我今天好累")


def test_parse_due_bad_dates():
    pd = M["parse_due"]
    now = _t(2026, 11, 26, 11, 50)
    for bad in ("2月30日", "11月31日", "4月31号", "2027年2月29日"):
        assert pd(bad, now) is None, bad
    lt = time.localtime(pd("2月29日", now))
    assert (lt.tm_mon, lt.tm_mday) == (2, 29) and lt.tm_year == 2028
    lt = time.localtime(pd("31号", now))                     # 11 月没有 31 号 → 12 月 31 日，不是 12 月 1 日
    assert (lt.tm_mon, lt.tm_mday) == (12, 31)
    lt = time.localtime(pd("明晚8点", now))
    assert (lt.tm_mday, lt.tm_hour) == (27, 20)


def test_guess_kind_and_batch():
    g = M["guess_kind"]
    assert g("他住在长沙") == "semantic"
    assert g("他不吃香菜") == "preference"
    assert g("他每天早上跑步") == "habit"
    assert g("别提他前任") == "taboo"
    assert g("他叫我宝宝") == "address"
    assert g("他今天加班到八点") == "episodic"
    s = M["MemoryStore"](os.path.join(tempfile.mkdtemp(), "t.db"))
    ids = s.add_many(["他住在长沙", "他今天加班", "他不吃香菜"], "u")
    kinds = [s.get(i)["kind"] for i in ids]
    assert kinds == ["semantic", "episodic", "preference"]
    ids2 = s.add_many(["他喜欢猫"], "u", kind="episodic")    # 指定了就照指定的
    assert s.get(ids2[0])["kind"] == "episodic"


def test_slim_without_vacuum():
    s = M["MemoryStore"](os.path.join(tempfile.mkdtemp(), "t.db"))
    mid = s.add("要删的", "u", "episodic", 0.5)
    c = s._conn()
    c.execute("UPDATE memories SET status='deleted', created_at=? WHERE id=?", (time.time() - 40 * 86400, mid))
    c.execute("UPDATE memories SET deleted_at=? WHERE id=?", (time.time() - 40 * 86400, mid))   # v5.17.2.4 按删除时间算
    c.commit()
    c.close()
    r = s.slim("u", vacuum=False)
    assert r["purged"] == 1 and s.get(mid) is None


def test_life_text_roundtrip_and_gaps():
    for name, prof in M["PROFILES"].items():
        back = M["parse_life"](M["to_text"](prof))
        assert back["work"] == prof["work"], name                 # 面板上导出再存回去，一模一样
        if "rest" in prof:
            assert back["rest"] == prof["rest"], name
    p = M["parse_life"]("9:00 起床\n10:00-18:00 上班\n19:00 看书")["work"]
    assert ("18:00", "19:00", ("没什么事，在歇着",)) in p               # 中间空着的补上
    p = M["parse_life"]("8:00-13:00 上课\n12:00 吃饭")["work"]
    assert p[1] == ("8:00", "12:00", ("上课",))                         # 跟下一段重叠的截掉


def test_life_add_remove_by_id():
    L = M["Life"]()
    now = _t(2026, 11, 26, 12)
    L.observe("我在追剧呢。我午饭吃的牛肉面", now)                      # 同一句里两件事，时间一样
    ids = [x["id"] for x in L.said]
    assert len(set(ids)) == 2
    assert L.remove(ids[0]) and len(L.said) == 1 and not L.remove(999)
    assert L.add("place", "在图书馆", now) and not L.add("xx", "a", now) and not L.add("doing", "", now)
    old = M["Life"]('{"day": "20261126", "said": [{"cat": "doing", "text": "追剧", "ts": 1}]}')
    assert old.said[0]["id"] == 1                                       # 老数据没有编号，读的时候补上
    rows = L.plan_rows(now, M["PROFILES"]["学生"])
    assert sum(1 for r in rows if r["now"]) == 1
    assert L.clear() == 2 and L.said == []


if __name__ == "__main__":
    n = 0
    for k, f in list(globals().items()):
        if k.startswith("test_") and callable(f):
            f()
            n += 1
    print(f"{n} 个都过了")
