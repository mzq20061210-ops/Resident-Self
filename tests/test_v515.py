"""v5.15 回归测试：依赖那句改成「我一直在」、她的精力、心里那块分区限字数、角色卡最后那句当提醒、
差评归纳成说话规则、撤销上一次自动整理、style.md 标题别名。

跑法（在插件目录里）：python -m pytest tests/test_v515.py -q
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

if "M" not in globals():
    sys.path.insert(0, str(ROOT))
    import persona as _persona    # noqa: E402
    import store as _store        # noqa: E402
    import style as _style        # noqa: E402
    import textutil as _tu        # noqa: E402
    M = {}
    for _m in (_tu, _store, _persona):
        M.update(vars(_m))
    M["style"] = _style
    import lore as _lore          # noqa: E402
    import speak as _speak        # noqa: E402
    M["lore"] = _lore
    M["speak"] = _speak


def test_reliance_line_no_push_away():
    rl = M["reliance_line"]
    a = rl("他", "只有你懂我")
    assert "一直都在" in a and "不劝他去找别人" in a
    assert "朋友" not in a and "家人" not in a                    # 他没提，就不劝他去找朋友家人
    b = rl("他", "我朋友都不理我，只有你懂我")
    assert "一直都在" in b and "顺着问问" in b and "你应该去找他们" in b   # 他提了，才顺着说（还要别说成「你应该」）
    assert rl("他") == rl("他", "")                              # 老的调用方式照样能用


def test_energy():
    eo, el = M["energy_of"], M["energy_line"]
    assert eo("在睡觉", 2) <= 0.2 and "困得不行" in el("在睡觉", 2)
    assert "没精神" in el("刚起床在洗漱", 7)
    assert "正忙着" in el("在上课", 10) and "不是冷淡" in el("在上课", 10)
    assert el("在追剧", 20) == ""                                  # 平时不说
    assert eo("在宿舍午睡", 13) <= 0.2                             # 午睡也算在睡
    assert eo("在追剧", 23) <= 0.3                                 # 深夜
    assert 0.05 <= eo("", 12) <= 1.0


def test_cap_groups():
    cg = M["cap_groups"]
    items = [(6, 21, "about", "他" * 80), (6, 22, "about", "他住在杭州"), (6, 23, "about", "他" * 150),
             (5, 31, "recall", "芒果过敏"), (1, 1, "", "今天几号"), (2, 10, "", "很晚了" * 50)]
    out, cut = cg(items)
    assert cut == 1                                                 # about 超了 200，丢最不要紧（排最后）的那条
    texts = [x[3] for x in out]
    assert "他住在杭州" in texts and "芒果过敏" in texts and "今天几号" in texts
    assert "很晚了" * 50 in texts                                    # 没有组的不管
    big = [(5, 31, "recall", "一" * 300)]
    out2, cut2 = cg(big)
    assert len(out2) == 1 and cut2 == 0                             # 一组至少留一条
    assert cg([], None) == ([], 0)


def test_card_anchor():
    ca = M["card_anchor"]
    md = "我叫小柚\n（角色卡作者写的，每轮都要记得）一直用温柔的语气，喊他哥哥。\n"
    assert ca(md) == "一直用温柔的语气，喊他哥哥。"
    assert ca("我叫小柚") == ""
    assert len(ca("（角色卡作者写的，每轮都要记得）" + "长" * 200)) == 80


def test_parse_rules():
    pr = M["parse_rules"]
    out = pr('好的 {"rules":["他累的时候我先陪着，不讲道理","别用AI的口气","少用波浪号","作为一个AI我会改进","短"]}')
    assert out == ["他累的时候我先陪着，不讲道理", "少用波浪号"]       # 提到 AI / 太短 / 出戏的不要
    assert pr("") == [] and pr("没有 JSON") == [] and pr('{"rules": "不是列表"}') == []
    p = M["rules_prompt"]("我叫小柚", [{"q": "好累", "reply": "以下是建议：1.", "why": "像客服"}])
    assert "【她的设定】" in p and "哪里不对：像客服" in p
    assert "说话规则" in M["RULES_SYSTEM"]


def test_undo_summary():
    us = M["undo_summary"]
    assert us({"added": [1, 2], "updated": [[3, 4]], "promises": [9]}) == "新记 2 条、改了 1 条、约定 1 条"
    assert us({}) == "什么都没改"


def test_style_alias_titles():
    ps = M["style"].parse_style
    secs = ps("## 我平时这样接\n我：抱抱\n## 我常说的\n嘿嘿\n## 我接话的办法（从差评归纳）\n- 先陪着\n## 我在乎的\n他开心")
    assert secs.get("examples") == "我：抱抱"
    assert secs.get("phrases") == "嘿嘿"
    assert secs.get("strategy") == "- 先陪着"
    assert secs.get("values") == "他开心"


def _st():
    fp = os.path.join(tempfile.mkdtemp(), "t.db")
    return M["MemoryStore"](fp)


def test_undo_extract_roundtrip():
    st = _st()
    o = "u1"
    old = st.add("他喜欢咖啡", o, "preference", 0.6)
    gone = st.add("他住在长沙", o, "semantic", 0.6)
    ops = [{"op": "ADD", "text": "他养了一只橘猫", "kind": "semantic"},
           {"op": "UPDATE", "id": old, "text": "他戒了咖啡，改喝茶"},
           {"op": "DELETE", "id": gone}]
    res = st.apply_ops(ops, o)
    j = dict(st.last_journal)
    assert res["add"] == 1 and res["update"] == 1 and res["delete"] == 1
    assert len(j["added"]) == 1 and j["updated"][0][0] == old and j["deleted"] == [gone]
    r = st.undo_extract(o, j)
    assert r == {"added": 1, "updated": 1, "deleted": 1}
    hits = [h["text"] for h in st.search("咖啡", o, 5)]
    assert "他喜欢咖啡" in hits and "他戒了咖啡，改喝茶" not in hits
    assert "他住在长沙" in [h["text"] for h in st.search("长沙", o, 5)]
    assert not [h for h in st.search("橘猫", o, 5) if h["text"] == "他养了一只橘猫"]


def test_promise_undo():
    st = _st()
    o = "u1"
    a = st.promise_add("周末陪他去看电影", o, None)
    b = st.promise_add("给他带蛋糕", o, None)
    st.promise_done(b, o)
    assert st.promise_undo(a, o) and not [p for p in st.promise_list(o, "open") if p["id"] == a]
    assert st.promise_undo(b, o, reopen=True) and [p for p in st.promise_list(o, "open") if p["id"] == b]
    assert not st.promise_undo(999, o)


# ── v5.15 后半：好评收示例、口头禅统计、主动间隔随机、角色卡 {{original}} / depth_prompt
def test_add_example():
    ae = M["add_example"]
    t, ok = ae("## 说话方式\n软软的\n", "今天好累", "抱抱～辛苦啦")
    assert ok and "## 我平时这样接\n他：今天好累\n我：抱抱～辛苦啦" in t
    t2, ok2 = ae(t, "你在干嘛", "在想你呀")
    assert ok2 and t2.count("## 我平时这样接") == 1 and "我：在想你呀" in t2
    assert not ae(t2, "", "抱抱～辛苦啦")[1]                  # 重复的不加
    assert not ae(t2, "q", "作为一个AI我很开心")[1]            # 出戏的不加
    assert not ae(t2, "q", "以下是建议：\n1. 休息")[1]        # 客服腔、列点的不加
    t3, ok3 = ae("## 我平时这样接\n我：嗯\n## 我常说的\n嘿嘿\n", "早", "早呀～")
    assert ok3 and t3.index("我：早呀～") < t3.index("## 我常说的")   # 加在这一节里，不加到下一节
    assert M["style"].parse_style(t3)["examples"].endswith("我：早呀～")


def test_phrase_rate_and_sent_len():
    rows = [{"text": "嘿嘿好呀"}, {"text": "嗯"}]
    assert M["phrase_rate"](rows, ["嘿嘿"]) == 0.5
    assert M["phrase_rate"](rows, []) is None
    assert M["avg_sent_len"]([{"text": "好呀。今天真开心！"}]) == 3.5
    txt = M["report_groups"]([("A 完整注入", [dict(M["mark_bad"](M["score_reply"]("嘿嘿好呀", [])), i=1, q="q",
                                                    kind="日常", text="嘿嘿好呀")])], "小柚", "他", 1.0, None, ["嘿嘿"])
    assert "口头禅出现在 100% 的回复里" in txt and "平均每句 4 字" in txt


def test_gap_jitter():
    gj = M["speak"].gap_jitter
    now = 1795700000.0
    a = gj("s1", now)
    assert 0 <= a <= 7200 and gj("s1", now) == a              # 同一天同一会话不变
    assert any(gj(f"s{i}", now) != a for i in range(2, 10))   # 不同会话不一样


def test_card_original_and_depth_prompt():
    nc = M["lore"].normalize_card
    raw = {"spec": "chara_card_v2", "data": {"name": "小柚", "description": "大学生",
           "system_prompt": "{{original}} 你是小柚", "post_history_instructions": "",
           "extensions": {"depth_prompt": {"prompt": "一直用温柔的语气", "depth": 4, "role": "system"}}}}
    c = nc(raw)
    assert c["system_prompt"] == "你是小柚"                          # {{original}} 去掉了
    assert c["post_history_instructions"] == "一直用温柔的语气"        # 没有 post_history 时用 depth_prompt
    md = M["lore"].card_to_self(c)
    assert M["card_anchor"](md) == "一直用温柔的语气"
    raw["data"]["post_history_instructions"] = "{{original}}喊他哥哥"
    assert nc(raw)["post_history_instructions"] == "喊他哥哥"         # 有 post_history 时以它为准
