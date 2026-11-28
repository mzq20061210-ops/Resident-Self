"""v5.12 回归测试：她只管说话——问旧事由插件判断、约定 / 日子交给后台整理、出戏的话交给后台改、
最近原话不和聊天记录重复。

跑法（在插件目录里）：python -m pytest tests/test_v512.py -q
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

if "M" not in globals():
    sys.path.insert(0, str(ROOT))
    import brain as _brain        # noqa: E402
    import persona as _persona    # noqa: E402
    import textutil as _tu        # noqa: E402
    M = {}
    for _m in (_tu, _brain, _persona):
        M.update(vars(_m))


# ── 他是不是在问旧事
def test_asks_recall_yes():
    ar = M["asks_recall"]
    for q in ("你还记得我上次说的那家店吗", "记不记得我们第一次见面", "我之前跟你说过我对芒果过敏",
"我们约好的那部电影是哪天", "你是不是忘了", "我跟你提过我妈吧",
              "我们什么时候认识的", "记得吗", "那次去海边你还记得不"):
        assert ar(q), q


def test_asks_recall_no():
    ar = M["asks_recall"]
    # v5.13 收紧：「上次你说要给我做蛋糕」只是提起旧事、没在问——普通检索照常会想起来，只是不再「翻深一点」
    for q in ("", "记得早点睡", "别忘了吃药", "记得吃饭哦", "今天好累", "你在干嘛", "嗯嗯", "晚安", "我爱你",
              "上次你说要给我做蛋糕"):
        assert not ar(q), q


# ── 这几句里有没有约定 / 日子（决定早点整理）
def test_commit_cue():
    cc = M["commit_cue"]
    for q in ("我生日是3月14日", "我们在一起的纪念日是5月20号", "明天陪我去看电影好不好", "答应我不许忘",
              "周六一起去吃火锅吧", "帮我记一下明天下午三点开会", "提醒我八点吃药", "我妈生日是农历三月初八",
              "好呀，说好了哦"):
        assert cc(q), q
    for q in ("", "今天好累", "明天要上班", "我喜欢草莓", "你在干嘛", "哈哈哈", "昨天加班到八点", "生日快乐"):
        assert not cc(q), q


# ── 出戏改写
def test_persona_is_ai():
    pa = M["persona_is_ai"]
    assert not pa("我叫小柚，二十岁，大二学生")
    assert pa("我是一个AI少女，叫小柚")
    assert pa("我是仿生人")
    assert not pa("")


def test_rewrite_prompt():
    system, user = M["rewrite_prompt"]("作为一个AI，我没有感情", "你是不是AI", "我叫小柚，二十岁。",
                                       ["早上好呀鹿鹿～", "", "嗯嗯我在"], "小柚", "他")
    assert "小柚" in system and "只输出改好的那句" in system and "不用硬说自己是真人" in system
    assert "【她的设定】\n我叫小柚" in user and "早上好呀鹿鹿～" in user
    assert "【他刚说的】你是不是AI" in user and "【她这句要改的】作为一个AI" in user
    _, u2 = M["rewrite_prompt"]("x", "q", "p", [], "", "他")
    assert "【她平时这样说话】" not in u2


def test_clean_rewrite():
    cr = M["clean_rewrite"]
    assert cr("改写：「哎呀我才不告诉你呢～」") == "哎呀我才不告诉你呢～"
    assert cr("“你猜呀”") == "你猜呀"
    assert cr("哼，你猜") == "哼，你猜"
    assert cr("") == ""
    assert cr("作为一个AI我没有感情") == ""            # 改出来还是出戏
    assert cr("我只是一个语言模型") == ""
    assert cr("好的，我按设定改成这样") == ""           # 在说改写这件事本身
    assert cr("啊" * 200) == ""                       # 太长
    assert cr("```py\nprint(1)\n```") == ""


# ── 后台整理顺带记约定 / 做到了的 / 日子
def test_extract_prompt_mentions_extras():
    s = M["extract_system"]("鹿鹿")
    assert "promises" in s and "done" in s and "days" in s and "鹿鹿的生日" in s
    p = M["build_extract_prompt"]([("鹿鹿", "明天陪我去看电影")], [], promises=[{"id": 3, "text": "周末去吃火锅"}])
    assert p.startswith("【还没兑现的约定】\n#3 周末去吃火锅")
    p0 = M["build_extract_prompt"]([("鹿鹿", "明天陪我去看电影")], [])
    assert "还没兑现的约定" not in p0                      # 不传就跟以前一样
    p1 = M["build_extract_prompt"]([("鹿鹿", "x")], [], promises=[])
    assert "【还没兑现的约定】\n（无）" in p1


def test_parse_extras():
    pe = M["parse_extras"]
    out = json.dumps({"ops": [], "promises": [{"text": "明天陪他去看电影", "due": "明天下午"}, {"text": "明天陪他去看电影"},
                                              {"text": "x"}, "坏的"],
                      "done": [3, "#4", 99, "abc"],
                      "days": [{"name": "他的生日", "date": "3月14日"}, {"name": "没日期"}, {"date": "5月1日"}]},
                     ensure_ascii=False)
    ex = pe("好的```json\n" + out + "\n```", [3, 4])
    assert ex["promises"] == [{"text": "明天陪他去看电影", "due": "明天下午"}]   # 重复的、太短的、不是对象的都不要
    assert ex["done"] == [3, 4]                                                # 只认给它看过的编号
    assert ex["days"] == [{"name": "他的生日", "date": "3月14日"}]
    assert pe("", []) == {"promises": [], "done": [], "days": []}
    assert pe('{"ops":[]}', [1]) == {"promises": [], "done": [], "days": []}     # 老格式的回答照样能读
    assert pe('{"promises": "不是列表", "done": 3}', [3]) == {"promises": [], "done": [], "days": []}
    assert M["parse_ops"](out, []) == []                                       # 不影响原来的 ops 解析


# ── 最近原话不和聊天记录重复
def test_hist_texts():
    ht = M["hist_texts"]
    ctx = [{"role": "user", "content": "早呀"}, {"role": "assistant", "content": "早上好呀 鹿鹿～"},
           {"role": "assistant", "content": [{"type": "text", "text": "哼，你猜"}, {"type": "image_url"}]},
           {"role": "tool", "content": "我记得：…"}, "坏的", {"role": "assistant", "content": None}]
    assert ht(ctx) == ["早上好呀鹿鹿～", "哼，你猜"]
    assert ht(None) == [] and ht([]) == []

    class Msg:
        role, content = "assistant", "对象格式的消息"
    assert ht([Msg()]) == ["对象格式的消息"]


def test_dedupe_recent():
    dr = M["dedupe_recent"]
    recent = "11-26 13:59 早上好呀鹿鹿～\n11-26 14:01 哼，你猜呀～反正我一直在这儿陪你\n11-26 14:02 嗯嗯"
    hist = ["早上好呀鹿鹿～今天也要开心", "哼，你猜呀～反正我一直在这儿陪你"]
    out, n = dr(recent, hist)
    assert n == 2 and out == "11-26 14:02 嗯嗯"          # 太短的「嗯嗯」对不上是哪句，留着
    out, n = dr("11-26 13:59 早上好呀鹿鹿～", hist)
    assert (out, n) == ("", 1)
    assert dr(recent, []) == (recent, 0) and dr(recent, None) == (recent, 0)
    assert dr("", hist) == ("", 0)
    out, n = dr("手写的一行，聊天记录里没有\n11-26 13:59 早上好呀鹿鹿～", hist)
    assert out == "手写的一行，聊天记录里没有" and n == 1
