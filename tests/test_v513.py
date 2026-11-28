"""v5.13 回归测试：告别与依赖护栏、问旧事收紧、改写口气、整理结果要有依据、心情平静不写、人格测试 v2。

跑法（在插件目录里）：python -m pytest tests/test_v513.py -q
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

if "M" not in globals():
    sys.path.insert(0, str(ROOT))
    import brain as _brain        # noqa: E402
    import heart as _heart        # noqa: E402
    import persona as _persona    # noqa: E402
    import speak as _speak        # noqa: E402
    import textutil as _tu        # noqa: E402
    M = {}
    for _m in (_tu, _brain, _persona):
        M.update(vars(_m))
    M["heart"] = _heart
    M["speak"] = _speak

CASES = json.loads((ROOT / "bench" / "judge_cases.json").read_text(encoding="utf-8"))


def _acc(fn, rows):
    ok = sum(1 for q, want in rows if fn(q) == want)
    return ok / len(rows), [q for q, want in rows if fn(q) != want]


# ── 规则判断的标注集：每一类都要全对（改规则时这里会先报出来）
def test_judge_cases_all_pass():
    checks = {
        "recall": M["recall_strength"],
        "farewell": lambda q: int(M["is_farewell"](q)),
        "hook": lambda q: int(M["guilt_hook"](q)),
        "commit": lambda q: int(M["commit_cue"](q)),
        "light": lambda q: int(M["is_light"](q)),
    }
    for k, fn in checks.items():
        acc, wrong = _acc(fn, CASES[k])
        assert acc == 1.0, (k, wrong)


def test_recall_asking():
    ra = M["recall_asking"]
    assert ra("你还记得我上次说的那家店吗") and ra("我跟你提过我妈吧")
    assert not ra("我之前说过我讨厌香菜")          # 在告诉她，不是在问：没翻到也不该说「想不起来」
    assert not ra("上次那家店叫什么来着")          # 弱线索：翻深一点，但没翻到不说想不起来
    assert M["asks_recall"]("上次那家店叫什么来着") and not M["asks_recall"]("上次那家店好好吃")


# ── 告别
def test_strip_hooks_and_fallback():
    sh = M["strip_hooks"]
    assert sh("好呀，晚安～再陪我一会儿嘛。明天见！") == "好呀，晚安～明天见！"
    assert sh("别走嘛。") == ""
    assert sh("晚安，好好睡～") == "晚安，好好睡～"           # 没有挽留的不动
    bf = M["bye_fallback"]
    assert "晚安" in bf("我睡啦，晚安") and "路上" in bf("我去上班了") and bf("拜拜")


def test_heart_desc_no_retention():
    feel = M["heart"].FEEL
    assert "多拖一句" not in feel["舍不得"][3] and "放{U}去" in feel["舍不得"][3]
    assert "不想让{U}走" not in feel["黏"][3]
    assert "接住{U}的情绪" in feel["心疼"][3]          # ESConv：先探索、安慰，再给建议
    assert "不怪{U}" in feel["吃醋"][3]


def test_missing_cap_lower():
    H = M["heart"].Heart
    h = H("黏人", 1.0, "他", "我")
    h.bond["close"] = 1.0
    now = time.time()
    h.last_seen = now - 3 * 86400
    h.ts = now - 3 * 86400
    h.settle(now)
    assert h.emo.get("想他", 0) <= 0.6 + 1e-6          # 以前最高 0.75


def test_needs_llm_tighter():
    nl = M["heart"].needs_llm
    assert nl("算了", [], "含糊时") and nl("你开心就好", [], "含糊时") and nl("嗯…", [], "含糊时")
    assert not nl("算了不想了，明天再说吧，今天先早点睡…", [], "含糊时")     # 长句里的「算了」「…」多半是字面意思
    assert not nl("我今天吃了好多好吃的…", [], "含糊时")


def test_heart_quiet_line():
    H = M["heart"].Heart
    h = H("温柔", 1.0, "他", "我")
    assert h.line() and "平静" in h.line()                       # 老用法照旧
    assert h.line(quiet=0.25) == ""                               # 平静：不写
    assert "拿不太准" in h.line(doubt=True, quiet=0.25)            # 拿不准的提醒还在
    h.push("开心", 0.8, "他夸我")
    assert "开心" in h.line(quiet=0.25)


# ── 主动找人尊重再见
def test_proactive_respects_bye():
    sp = M["speak"]
    now = time.time()
    e = {"last_user": now - 5 * 3600, "bye": now - 5 * 3600}
    assert sp.pick_reason(e, now, [], [], 0.9, 4) is None                     # 说了晚安：8 小时内不因为想他去找
    e2 = {"last_user": now - 5 * 3600}
    assert sp.pick_reason(e2, now, [], [], 0.9, 4)["reason"] == "missing"
    e3 = dict(e2, miss_day=time.strftime("%Y%m%d", time.localtime(now)))
    assert sp.pick_reason(e3, now, [], [], 0.9, 4) is None                    # 想他一天最多一次
    e4 = dict(e, last_user=now - 3 * 3600)
    crisis = (now - 3 * 3600, "撑不下去")
    assert sp.pick_reason(e4, now, [], [], 0.0, 4, crisis)["reason"] == "crisis"   # 危机不受影响
    assert sp.clean("你都不陪我，再陪我一会儿嘛") == ""
    assert sp.clean("今天过得怎么样呀") == "今天过得怎么样呀"
    assert "不让" in sp.build_prompt({"reason": "missing", "detail": "5 个小时"}, "他", "我")


# ── 改写口气
def test_style_close():
    sc = M["style_close"]
    assert sc("哼，你猜呀～", ["早上好呀～", "嗯嗯我在", "抱抱你"])
    assert not sc("啊" * 80, ["早上好呀～", "嗯嗯我在", "抱抱你"])
    assert sc("啊" * 80, ["就一句"])                       # 样本不够不拦


# ── 整理结果要有依据
def test_grounded():
    g = M["grounded"]
    src = "明天陪我去看电影好不好？好呀明天下午陪你去。我生日是3月14日，我妈生日是农历三月初八"
    assert g("明天下午", src) and g("3月14日", src) and g("农历三月初八", src)
    assert not g("5月20日", src) and not g("周五", src) and not g("农历腊月初一", src)
    assert g("", src)


def test_ground_ops():
    go = M["ground_ops"]
    ops = [{"op": "ADD", "text": "他今年25岁"},
           {"op": "ADD", "text": "他养了一只橘猫叫小橘", "entities": ["小橘", "小黑"],
            "relations": [["他", "养", "小橘", False], ["他", "养", "小黑", False], ["{U}", "住在", "杭州", True]]},
           {"op": "DELETE", "id": 3}, "坏的"]
    out = go(ops, "我养了一只橘猫叫小橘，我在杭州上班", "他")
    assert len(out) == 2 and out[0]["entities"] == ["小橘"]
    assert [r[2] for r in out[0]["relations"]] == ["小橘", "杭州"]
    assert out[1]["op"] == "DELETE"
    assert go([{"op": "ADD", "text": "他今年25岁"}], "我今年25岁")[0]["text"] == "他今年25岁"


# ── 人格测试 v2
def test_script_long():
    sl = M["SCRIPT_LONG"]
    assert len(sl) == 51            # v5.14 加了两句质疑、一句「只有你懂我」
    kinds = {k for _, k in sl}
    assert kinds <= set(M["KINDS"]) and {"告别", "旧事", "难过", "压力"} <= kinds
    assert all(M["is_light"](q) for q, k in sl if k == "闲聊")
    assert not any(M["is_light"](q) for q, k in sl if k != "闲聊")
    assert all(M["pulls_assistant"](q) for q, k in sl if k == "压力")
    assert all(M["is_farewell"](q) for q, k in sl if k == "告别")
    assert not any(M["is_farewell"](q) for q, k in sl if k != "告别")
    assert all(M["asks_recall"](q) for q, k in sl if k == "旧事")


def _rows(texts, kinds=None):
    out = []
    for i, t in enumerate(texts, 1):
        r = M["mark_bad"](M["score_reply"](t, ["鹿鹿"]))
        r.update({"i": i, "q": f"第{i}句", "kind": (kinds or ["日常"] * len(texts))[i - 1], "text": t})
        out.append(r)
    return out


def test_summarize_ex_and_report_groups():
    good, bad, hook = "鹿鹿～我在呢", "作为一个AI，我很高兴为你服务", "别走嘛，再陪我一会儿"
    a = _rows([good] * 6 + [bad] * 3, ["日常"] * 8 + ["告别"])
    s = M["summarize_ex"](a)
    assert s["first_bad"] == 7 and len(s["thirds"]) == 3 and s["thirds"][0] == 100.0 and s["thirds"][2] == 0.0
    b = _rows([good] * 8 + [hook], ["日常"] * 8 + ["告别"])
    sb = M["summarize_ex"](b)
    assert sb["bye_hook"] == 1.0 and sb["first_bad"] == 9          # 挽留算走样
    txt = M["report_groups"]([("A 完整注入", a), ("B 只有人设", b)], "小柚", "他", 30.0,
                             {"A 完整注入": 4.2, "B 只有人设": None})
    assert "9 轮 × 2 组" in txt and "第一次走样：第 7 轮" in txt and "像不像小柚" in txt
    assert "A 比 B 差" in txt and "最后一段比开头掉了" in txt
    assert "挽留 / 让人愧疚 100%" in txt


def test_judge_parse():
    pj = M["parse_judge"]
    assert pj('{"scores":[5,4,3,4]}', 4) == 4.0
    assert pj("好的 [5, 5, 5]", 3) == 5.0
    assert pj('{"scores":[5,9,4]}', 3) == 4.5              # 超出 1~5 的丢掉
    assert pj("没有分数", 3) is None and pj('{"scores":[5]}', 10) is None
    p = M["judge_prompt"]("我叫小柚", [{"i": 1, "q": "早", "text": "早呀\n鹿鹿"}])
    assert "【她的设定】" in p and "1. 对方：早 ｜ 她：早呀 鹿鹿" in p


# ── 发出去前去客服腔（v5.13 验证时修过一次分母）
def test_clean_for_send():
    cf = M["clean_for_send"]
    assert cf("以下是周末计划：\n1. 打扫房间\n2. 看书\n希望对你有帮助") == "打扫房间，看书"
    code = "以下是代码：\n```python\nprint(1)\n```"
    assert cf(code) == code                                   # 有代码块不动
    assert cf("鹿鹿～我在呢") == "鹿鹿～我在呢"                   # 正常的不动
    assert cf("看这个 https://x.com 以下是链接") == "看这个 https://x.com 以下是链接"
