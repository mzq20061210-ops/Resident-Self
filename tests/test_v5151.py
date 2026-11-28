"""v5.15.1 回归测试：把已知的缺点修掉——他要列点时别清列点、中文数字对得上依据、「我会一直等你」不算挽留、
心情好时同一句夸奖更动心。

跑法（在插件目录里）：python -m pytest tests/test_v5151.py -q
（对话历史同步、提醒句上限、多次撤销、决策模型熔断、/自检 真机核对要真插件跑，见 tests/itest_v5151.py 的说明）
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

if "M" not in globals():
    sys.path.insert(0, str(ROOT))
    import persona as _persona    # noqa: E402
    import textutil as _tu        # noqa: E402
    import heart as _heart        # noqa: E402
    import evals as _evals        # noqa: E402
    M = {}
    for _m in (_tu, _persona):
        M.update(vars(_m))
    M["heart"] = _heart
    M["evals"] = _evals


def test_wants_list():
    wl = M["wants_list"]
    for q in ("帮我列一下周末要做的事", "分点写", "给我个清单", "步骤是什么", "列个表格", "要点有哪些"):
        assert wl(q), q
    for q in ("今天好累", "你在干嘛", "排队排了好久", "列车晚点了", ""):
        assert not wl(q), q


def test_clean_for_send_keeps_list_when_asked():
    cfs = M["clean_for_send"]
    r = "以下是周末计划：\n1. 打扫房间\n2. 去超市\n3. 看电影\n希望对你有帮助！"
    kept = cfs(r, "帮我列一下周末要做的事，分点写")
    assert "1." in kept and "2." in kept and "3." in kept          # 他要的就是列点：序号留着
    assert "希望对你有帮助" not in kept                              # 客服套话照样去掉
    plain = cfs(r, "周末好无聊")
    assert "1." not in plain and "希望对你有帮助" not in plain       # 他没要：照旧并成她说话的样子
    assert cfs(r) == plain                                          # 老的调用方式照样能用


def test_cn_digits_and_grounded():
    cd, g = M["cn_digits"], M["grounded"]
    assert cd("我二十五岁") == "我25岁"
    assert cd("三月十四号") == "3月14号"
    assert cd("十点见") == "10点见"
    assert cd("一起去吃饭") == "一起去吃饭"                          # 没单位的「一」不动
    assert cd("农历三月初八") == "农历3月初八"                       # 农历日子不动
    assert cd("一百二十块") == "120块"
    assert g("25岁", "我今年二十五岁啦")
    assert g("3月14日", "三月十四号是我生日")
    assert g("二十五岁", "我25岁")
    assert not g("26岁", "我今年二十五岁")                          # 编的照样拦
    assert g("明天下午", "明天下午一起去吧")
    assert not g("后天", "明天去吧")


def test_wait_for_you_not_hook():
    gh = M["guilt_hook"]
    assert not gh("我会一直等你")
    assert not gh("晚安，我会一直等你回来的～")
    assert gh("再陪我一会儿嘛")
    assert gh("你一走我就好无聊")
    assert gh("明天告诉你一个秘密")


def test_good_mood_amplifies_praise():
    ok, why = M["evals"].h_good_mood_amplifies(M["heart"])
    assert ok, why


def test_list_keep_drops_whole_service_sentence():
    cfs = M["clean_for_send"]
    q = "帮我列一下周末要做的事，分点写"
    a = cfs("以下是周末计划：\n1. 打扫房间\n2. 去超市\n3. 看电影\n希望对你有帮助！", q)
    assert a == "周末计划：\n1. 打扫房间\n2. 去超市\n3. 看电影"           # 不剩一行孤零零的「！」
    b = cfs("以下是：\n1. 打扫\n2. 看书\n\n希望对你有帮助！如果还有问题随时问我~", q)
    assert b == "1. 打扫\n2. 看书"                                      # 套话那一整句都去掉
    assert cfs("1. 打扫\n2. 看书\n希望以上内容对你有所帮助。", q) == "1. 打扫\n2. 看书"
    assert cfs("希望对你有帮助！", q) == "希望对你有帮助！"                # 全是套话：不清空


def test_good_mood_does_not_undo_habituation():
    ok, why = M["evals"].s_habituation(M["heart"])                     # 加成 0.8 后同一句连夸 8 遍别又顶满
    assert ok, why
