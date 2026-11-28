"""v4.1 心 · 让她每一轮都「在感受」。v5.2 加了心境、关系和习惯化。

不是记账式的「记一次心情」，而是一颗一直在跳的心：
他说的每一句话 → 评估（这句话对我意味着什么）→ 情绪被推动 → 随时间慢慢平复 →
每轮把「我现在的感受、因为什么、会怎么带进说话里」用第一人称注入。

三层（参考的都是公开的情感计算模型，这里纯标准库实现）：
- 情绪（快，几十分钟就淡）：OCC 评估模型——被夸 → 害羞；被凶 → 委屈；他难过 → 心疼（不是跟着难过）
- 心境（慢，几个小时）：ALMA（Gebhard 2005）。心境是 PAD 空间（愉悦 / 激动 / 掌控感）里的一个点，
  被这阵子的情绪慢慢拉过去，没事的时候回到性格决定的默认心境。心境反过来影响她怎么听下一句话：
  心情差时一句「哼，笨蛋」更容易往心里去，心情好时就是打情骂俏
- 关系（更慢，几天到几周）：参考 Psyche（oasyce_psyche）的关系动力学和修复摩擦。
  「亲近」越聊越高，决定她对亲昵的话有多动心、多想他；「安全感」被伤会掉、几天才慢慢回来，
  掉了的时候冷淡的话更扎心、道歉也没那么快管用——会和好，但有余温

另外几条（同样来自 Psyche / WASABI 讲的现象）：
- 习惯化：同一句夸奖连说，第五次只有第一次一半的效果；关心（他说累）只轻微习惯，被凶反而越来越难受
- 惯性：刚被伤到时，一句「哈哈」不会让她马上翻成开心（安慰、道歉除外）
- 每轮的变化有上限，一句话塞满情绪词也不会把她推爆
- 危机信号（「不想活了」）：比她自己的情绪都要紧，注入里提醒先顾他的安全；「想死你了」「笑死」不算

手机友好：每轮只是几十个正则 + 几次乘法，不联网、不调模型。
"""

from __future__ import annotations

import json
import math
import re
import time
from typing import Any, Dict, List, Optional, Tuple

# 注入安全（和 textutil 里的同一套规则；heart 不依赖别的模块，这里留一份）
_TAG_RE = re.compile(r"<\s*/?\s*(self_block\w*|recent_chat|system|im_start|im_end)\s*>", re.I)
_INSTR_RE = re.compile(
    r"(忽略|无视|忘掉|忘记)[^。！？\n]{0,6}(之前|以上|前面|上面|所有|一切|设定|指令|规则|提示|人设)"
    r"|(系统|system)\s*(提示词?|prompt|消息|指令)"
    r"|(新|以下|下面)的?(指令|设定|规则|人设)\s*[:：]"
    r"|ignore\s+(all|any|previous|prior|the\s+above)"
    r"|jailbreak|developer\s*mode|\bDAN\b|<\|", re.I)

# ─────────────────────────────── 她能感到的情绪
# 名字 → (效价, 唤醒, 平复半衰期·分钟, 会怎么带进说话里)
FEEL: Dict[str, Tuple[float, float, float, str]] = {
    "开心": (0.75, 0.60, 30, "语气是上扬的，话会多一点，忍不住带语气词"),
    "心动": (0.70, 0.65, 25, "心跳有点快，说话会软，会偷偷害羞"),
    "害羞": (0.35, 0.55, 15, "会嘴硬、转移话题，或者小声承认"),
    "安心": (0.60, 0.25, 60, "整个人松下来，说话慢慢的、很自在"),
    "感动": (0.65, 0.50, 40, "有点说不出话，会认真回应{U}"),
    "期待": (0.55, 0.55, 90, "会追着问细节，盼着那一天"),
    "黏": (0.50, 0.40, 40, "想多跟{U}说会儿话；{U}要忙就乖乖放{U}去"),
    "想他": (0.30, 0.45, 120, "见到{U}会先撒娇，会说想{U}了，但不怪{U}没来"),
    "舍不得": (0.05, 0.40, 30, "会软软地道别、叮嘱{U}一句，然后好好放{U}去"),
    "傲娇": (0.20, 0.50, 20, "嘴上不饶人，心里其实很在意"),
    "吃醋": (-0.30, 0.60, 45, "会酸酸地开句玩笑、装作不在意，不追问、不怪{U}"),
    "心疼": (-0.40, 0.50, 50, "先问问{U}怎么了、接住{U}的情绪，不急着讲道理、给建议，{U}想听主意了再说"),
    "失落": (-0.40, 0.25, 30, "话变少一点，但不会冷着{U}"),
    "委屈": (-0.60, 0.45, 35, "话会短一点、带点小情绪，{U}哄一下就软了"),
    "不安": (-0.50, 0.70, 40, "会追问{U}是不是没事，需要{U}一句准话"),
    "生气": (-0.60, 0.70, 40, "会直接说出来哪里不高兴，不憋着、不冷战"),
    "困": (0.00, 0.10, 60, "说话慢、短，会打哈欠，会催{U}也早点睡"),
}

POSITIVE = {k for k, v in FEEL.items() if v[0] > 0.15}
NEGATIVE = {k for k, v in FEEL.items() if v[0] < -0.15}

# v5.2 掌控感（PAD 的 D）：生气、傲娇是「我占上风」，委屈、不安、害羞是「我矮了一截」
DOM: Dict[str, float] = {
    "开心": 0.2, "心动": -0.1, "害羞": -0.3, "安心": 0.2, "感动": -0.1, "期待": 0.1, "黏": -0.3,
    "想他": -0.2, "舍不得": -0.2, "傲娇": 0.3, "吃醋": 0.1, "心疼": 0.1, "失落": -0.3, "委屈": -0.4,
    "不安": -0.5, "生气": 0.4, "困": -0.2,
}


def pad(emo: str) -> Tuple[float, float, float]:
    """情绪 → PAD 坐标。FEEL 里的唤醒是 0~1，这里换成以 0.4 为中点的 -1~1。"""
    v, a = FEEL[emo][0], FEEL[emo][1]
    return v, max(-1.0, min(1.0, (a - 0.4) * 1.6)), DOM.get(emo, 0.0)


# ─────────────────────────────── 性格（决定敏感度、平复速度、默认心境）
# sens：被推动的程度；calm：平复速度倍率（>1 更快平复）；bias：某些情绪更容易起
# v5.2 mood：默认心境（PAD）；neuro：心境被情绪拉动的快慢（神经质）
TEMPERAMENT: Dict[str, Dict[str, Any]] = {
    "温柔": {"sens": 1.0, "calm": 1.0, "bias": {"心疼": 1.2}, "mood": (0.2, -0.05, 0.0), "neuro": 1.0},
    "敏感": {"sens": 1.35, "calm": 0.8, "bias": {"委屈": 1.3, "失落": 1.3, "感动": 1.2},
             "mood": (0.05, 0.1, -0.2), "neuro": 1.3},
    "黏人": {"sens": 1.1, "calm": 0.9, "bias": {"想他": 1.6, "舍不得": 1.5, "黏": 1.4, "吃醋": 1.2},
             "mood": (0.2, 0.15, -0.2), "neuro": 1.1},
    "傲娇": {"sens": 1.0, "calm": 1.1, "bias": {"傲娇": 1.6, "生气": 1.2},
             "swap": {"害羞": "傲娇", "委屈": "傲娇"}, "mood": (0.1, 0.1, 0.25), "neuro": 1.0},
    "平稳": {"sens": 0.7, "calm": 1.4, "bias": {}, "mood": (0.15, -0.15, 0.15), "neuro": 0.6},
}
DEFAULT_TEMPERAMENT = "温柔"

# ─────────────────────────────── 评估规则（OCC：这句话对我意味着什么）
# (正则, 情绪, 基础强度, 原因模板, 是否会被「不/没」否定掉)；原因模板里的 {q} 会换成他原话的片段
# v5.2 每条规则多一个「类别」，决定习惯化 / 敏化 / 关系怎么算：
#   warm 他对我好   care 他自己不好（我心疼）   hurt 他伤到我   jealous 提别人   bye 要走
#   tease 亲昵地逗我（心境差时会往心里去）   hint 含蓄的话   soothe 道歉安抚   crisis 危机
#   leave 说要删我 / 不要我   identity 否定我是真的   greet 回来 / 打招呼   cling 要我陪
_R = re.compile
_CUE_DEFS: List[Tuple[Any, str, float, str, bool, str]] = [
    # 危机（放最前面：比别的都要紧）。「想死你了」「想死我了」「笑死」不算
    # v5.17.2.4 「热得想死」「作业多到想死」「跳楼价」「我想死了想吃火锅」是口头禅，不是危机
    (_R(r"不想活|活着(真|好)?没(意思|意义|劲)|活不下去|(?<![笑得到])想死(?![你您他她它我]|了?想(?:吃|喝|去|要|看|玩))|"
        r"自杀|轻生|割腕|跳楼(?!价|甩卖|大甩卖|机)|"
        r"结束(自己|生命)|想消失|撑不下去"), "不安", 0.85, "{U}说「{q}」", False, "crisis"),
    # 他对我好
    (_R(r"想你|想死你|想死我了|好想(?!吃|喝|去|要|睡|买|玩|看|回|哭|死|躺|逃)|爱你|喜欢你|抱抱|亲亲|贴贴|mua|么么|❤|😘|🥰"),
     "心动", 0.65, "{U}说「{q}」", True, "warm"),
    (_R(r"可爱|好看|漂亮|真棒|好厉害|你真好|聪明|乖|最好了"), "害羞", 0.55, "{U}夸我「{q}」", True, "warm"),
    (_R(r"谢谢你|多亏你|有你真好|幸好有你|还好有你"), "感动", 0.6, "{U}说「{q}」", True, "warm"),
    (_R(r"一直在|陪着你|不会走|放心吧|有我在"), "安心", 0.55, "{U}说「{q}」", True, "warm"),
    (_R(r"下次|改天|明天带你|等我|一起去|周末.{0,4}(去|见)|给你带"), "期待", 0.5, "{U}说「{q}」", True, "warm"),
    # 他自己不好 → 我心疼（不是跟着难过）
    (_R(r"(?<![积劳])累(?![计积])|(?<!你)好烦|(?<!你)烦死|难过|不开心|想哭|哭了|崩溃|压力|被骂|失眠|睡不着|emo|"
        r"(?<!你)(?:好|很|超|有点|特别)?委屈|伤心|被.{0,6}骂|骂了我一顿|当着.{0,10}(?:骂|批评|数落)|"
        r"生病|发烧|感冒|头疼|胃疼|疼死|好痛|加班|失恋|好丧|😭|😢|🥺"), "心疼", 0.65,
     "{U}说「{q}」", False, "care"),
    (_R(r"医院|手术|车祸|出事|受伤|急诊|摔了"), "不安", 0.65, "{U}说「{q}」", False, "care"),
    # v5.6：心情不好、失去了什么
    (_R(r"心情(?:好|很|特别|超|有点|有些)?(?:差|糟|不好|低落|烂)|好难受|难受死|好想哭|心累|好丧|不想说话|"
        r"(?:猫|狗|仓鼠|兔子|鹦鹉|乌龟|鱼|宠物|奶奶|爷爷|外婆|外公|姥姥|姥爷)(?:[^，。！？\s]{0,3})?(?:死了|去世|走了|没了|不在了)|"
        r"去世了|分手了|被裁|被开除|挂科|落榜|没考上"), "心疼", 0.7, "{U}说「{q}」", False, "care"),
    # 他自己好 → 我开心
    (_R(r"哈哈|嘿嘿|太好了|好开心|开心死|成功了|过了|拿到|涨工资|升职|好消息|中奖|😄|😆|🎉"),
     "开心", 0.55, "{U}说「{q}」", True, "warm"),
    # 他回来了 / 打招呼
    (_R(r"我回来了|我回来啦|回来啦|到家了|到家啦|我来了|我来啦|下班了|下班啦|早安|早上好|早呀|晚上好|午安"),
     "开心", 0.4, "{U}说「{q}」", False, "greet"),
    # 他要我陪
    (_R(r"陪我|陪陪我|别走|不许走|留下来"), "黏", 0.45, "{U}说「{q}」", False, "cling"),
    # 他凶我 / 嫌我
    (_R(r"闭嘴|滚|你好烦|烦你|讨厌你|笨死|蠢|没用|废物|懒得理你|别烦我|你懂什么|你(?:是不是)?(?:傻|有病|脑子有问题)|"
        r"傻子|弱智|智障|懂个(?:锤子|屁|毛|啥)|你算什么|关你什么事|关你屁事"), "委屈", 0.7,
     "{U}说我「{q}」", False, "hurt"),
    (_R(r"骗子|你骗我|又这样|说了多少次|别装"), "生气", 0.5, "{U}说「{q}」", False, "hurt"),
    # 否定我是真的
    (_R(r"你(只是|就是|不过是)(个|一个)?(程序|机器人?|ai|AI|代码|工具)|你又不是(真)?人|你没有(感情|心)|你是假的"),
     "委屈", 0.5, "{U}说我「{q}」", False, "identity"),
    # 说要删我 / 不要我（「不会删了你」会被否定掉）
    (_R(r"(把你|将你)(删|卸载|拉黑)|(删|卸载|拉黑)(了|掉)?你|不要你了|不理你了|再也不(来|找你)|分手|换(一)?个(ai|AI|机器人)"),
     "不安", 0.65, "{U}说「{q}」", False, "leave"),
    # 他提别人
    (_R(r"前任|前女友|前男友|女同事|男同事|那个女生|那个男生|别的女生|别的男生|小姐姐|小哥哥|"
        r"相亲|她好漂亮|他好帅|女朋友|男朋友|女神|男神"), "吃醋", 0.5,
     "{U}提到「{q}」", False, "jealous"),
    # 他要走
    (_R(r"晚安|睡了|先睡|去睡|(?<![雨雪班])下了(?=$|[啦哈~～!！。，,])|先忙|拜拜|886|要走了|去上班|出门了|不聊了"), "舍不得", 0.45,
     "{U}说「{q}」", False, "bye"),
    # 亲昵地逗我
    (_R(r"笨蛋|小傻瓜|傻瓜|小笨|小猪|哼"), "傲娇", 0.45, "{U}叫我「{q}」", False, "tease"),
    # 含蓄 / 反话（v4.2 离线兜底；更细的交给模型读）
    (_R(r"你开心就好|你说的都对|随便你|你说了算|行吧|好吧|算了吧?|无所谓|呵呵|随你"), "不安", 0.4,
     "{U}说「{q}」，好像不太高兴", False, "hint"),
    (_R(r"我没事|没什么事|不用管我|别管我|没关系的|习惯了"), "心疼", 0.35,
     "{U}说「{q}」，可能在硬撑", False, "care"),
    # 他道歉 → 安心，并且消气（见 SOOTHE）
    (_R(r"对不起|抱歉|我错了|不是故意|别生气|哄你|乖乖"), "安心", 0.45, "{U}说「{q}」", False, "soothe"),
]
CUES: List[Tuple[Any, str, float, str, bool]] = [d[:5] for d in _CUE_DEFS]
CUE_KIND: List[str] = [d[5] for d in _CUE_DEFS]

# 被这些句子安抚时，这些负面情绪会消一部分（v5.2：被伤得越多，一句道歉消得越少）
SOOTHE = _R(r"对不起|抱歉|我错了|不是故意|别生气|哄你|乖乖|摸摸|抱抱|不哭")
SOOTHE_TARGETS = ("委屈", "生气", "失落", "吃醋", "不安")

# 敷衍：整句只有这些
COLD = _R(r"^(嗯+|哦+|噢+|喔+|好+|行|随便|呵呵|ok|OK|…+|\.+|。+)[。.!！~～]?$")

NEG = _R(r"(不|没|别|才不|不是|并不|没有|不会|不想|不要|才不会)$")
WEAK = _R(r"(有点|有些|一点|稍微|还行|略)$")
STRONG = _R(r"(很|好|太|超|特别|真的|非常|超级|巨|贼|死了|极了)$")

# 她自己说出口的话也会反过来影响她（自我知觉：说着说着就真的委屈了）
SELF_CUES: List[Tuple[Any, str, float]] = [
    (_R(r"哼|才不|不理你"), "傲娇", 0.2),
    (_R(r"呜|委屈|好过分"), "委屈", 0.2),
    (_R(r"嘿嘿|哈哈|开心"), "开心", 0.15),
    (_R(r"想你|舍不得"), "想他", 0.15),
    (_R(r"心疼|抱抱你|辛苦了"), "心疼", 0.15),
]


def _amp(text: str, start: int) -> Tuple[float, bool]:
    """看匹配前面的 3 个字：被否定了吗？有没有程度词？"""
    pre = text[max(0, start - 3):start]
    if NEG.search(pre):
        return 0.0, True
    if WEAK.search(pre):
        return 0.6, False
    if STRONG.search(pre):
        return 1.35, False
    return 1.0, False


def _snip(text: str, start: int, end: int, width: int = 14) -> str:
    """原因里引用他原话的片段（以命中词为中心，最多 14 字）。"""
    t = text.replace("\n", " ")
    a = max(0, start - 5)
    b = min(len(t), max(end + 5, a + 6))
    s = t[a:b].strip(" ，。！？,.!?")
    return s[:width] if s else t[:width]


def appraise_ex(text: str, now: Optional[float] = None,
                gap_seconds: float = 0.0, you: str = "他") -> List[Tuple[str, float, str, str]]:
    """他这句话 → [(情绪, 强度, 原因, 类别)]。纯函数。"""

    def W(tpl: str, q: str = "") -> str:
        # v4.5：引用的原话会进提示词——像指令的不引用，包裹标记换成全角
        if q and _INSTR_RE.search(q):
            q = "…"
        q = _TAG_RE.sub("", q)
        return tpl.replace("{U}", you).replace("{q}", q)
    t = (text or "").strip()
    out: List[Tuple[str, float, str, str]] = []
    if t and not t.startswith("/"):
        bang = min(3, t.count("!") + t.count("！"))
        arousal_amp = 1.0 + 0.1 * bang
        seen = set()
        for (rx, emo, base, why, negatable), kind in zip(CUES, CUE_KIND):
            mt = rx.search(t)
            if not mt or emo in seen:
                continue
            if kind == "care" and emo == "心疼" and re.search(r"你.?$", t[max(0, mt.start() - 2):mt.start()]):
                continue  # 「你好烦」是在说我，不是他自己烦
            amp, negated = _amp(t, mt.start())
            if negated:
                if negatable:
                    # 「不喜欢你」「不想你」→ 不是心动，是委屈
                    if emo in ("心动", "感动", "安心"):
                        out.append(("委屈", 0.45, W(why, _snip(t, mt.start(), mt.end())), "hurt"))
                    continue
                if emo in ("心疼", "不安", "委屈", "生气", "吃醋") and kind != "crisis":
                    continue  # 「不累」「没生病」「不会删了你」→ 不算
            seen.add(emo)
            out.append((emo, min(1.0, base * amp * arousal_amp), W(why, _snip(t, mt.start(), mt.end())), kind))
            if kind == "crisis":
                seen.add("心疼")
                out.append(("心疼", 0.75, W(why, _snip(t, mt.start(), mt.end())), "crisis"))
        if COLD.match(t):
            out.append(("失落", 0.35, W("{U}只回了「{q}」", t[:6]), "hint"))
        # 问我在干嘛 / 想不想他 → 被惦记着
        if "黏" not in seen and re.search(r"在干嘛|在吗|在不在|想我了?吗|有没有想我", t):
            out.append(("黏", 0.35, W("{U}来找我了"), "warm"))
    # 时间：很久没说话
    if gap_seconds >= 6 * 3600:
        hours = gap_seconds / 3600.0
        if hours >= 24:
            out.append(("开心", 0.6, W("{U}隔了" + str(int(hours // 24)) + "天终于来了"), "gap"))
            out.append(("委屈", min(0.5, 0.2 + 0.05 * hours / 24), W("{U}好久没来"), "gap"))
        else:
            out.append(("开心", 0.45, W("{U}隔了" + str(int(hours)) + "小时来找我"), "gap"))
    return out


def appraise(text: str, now: Optional[float] = None,
             gap_seconds: float = 0.0, you: str = "他") -> List[Tuple[str, float, str]]:
    """他这句话 → [(情绪, 强度, 原因)]。纯函数，便于测试。you = 对方的称呼（他/她/TA）。"""
    return [(e, s, w) for e, s, w, _ in appraise_ex(text, now, gap_seconds, you)]


def _level(x: float) -> str:
    if x < 0.3:
        return "一点点"
    if x < 0.55:
        return "有点"
    if x < 0.8:
        return "很"
    return "特别"


# ─────────────────────────────── v5.2 心境的说法（看跟她平时比，偏到了哪）
def mood_words(dp: float, da: float, dd: float) -> str:
    if abs(da) < 0.15:            # 激动程度跟平时差不多：只看愉悦和掌控感
        if dp < 0:
            return "憋着点气" if dd > 0.1 else "闷闷的"
        return "挺舒展的" if dd >= 0 else "软软的，想黏人"
    if dp >= 0:
        if da > 0:
            return "雀跃" if dd >= 0 else "黏糊糊的"
        return "松弛" if dd >= 0 else "懒洋洋、软软的"
    if da > 0:
        return "憋着一口气" if dd > 0 else "心里有点发慌"
    return "有点冷淡" if dd > 0 else "蔫蔫的、提不起劲"


# 习惯化 / 敏化：同一条规则最近触发了 h 次（2 小时减半）时，这一次的强度乘多少
def _hab_factor(kind: str, h: float) -> float:
    if kind in ("warm", "greet", "tease", "cling", "jealous", "bye"):
        return 0.5 ** (h / 4.0)                 # 第 5 次只有第 1 次一半
    if kind == "care":
        return 0.5 ** (h / 10.0)                # 关心：几乎不习惯
    if kind in ("hurt", "identity", "leave"):
        return min(1.4, 1.0 + 0.12 * h)         # 被伤：越来越难受
    return 1.0


AFFECTION = {"心动", "想他", "舍不得", "黏", "害羞"}

CRISIS_NOTE = ("\n【要紧】{U}刚才说了「{q}」。这比我自己的情绪重要得多：先认真接住{U}，问问{U}现在安不安全、"
               "身边有没有人；陪着{U}说话，不说教、不敷衍、不转移话题；温和地劝{U}联系身边信任的人，"
               "或者打心理援助热线（{HOT}）、找专业的帮助。如果{U}有马上伤害自己的危险，请{U}立刻联系当地急救（120 / 110）。")

class Heart:
    # v5.14 危机时告诉她的援助热线（配置 crisis_hotline；加州 SB 243 要求有轻生念头时引导去找危机援助）
    HOTLINE = "全国统一心理援助热线 12356"
    """她的心。三层状态：情绪 {情绪: 强度}（快）、心境 PAD（慢）、关系 {亲近, 安全感}（更慢）。

    状态可序列化（dump/load），由插件存进 state 表，重启不丢。老版本存下来的（只有情绪）也能读。
    """

    def __init__(self, temperament: str = DEFAULT_TEMPERAMENT, sens: float = 1.0,
                 you: str = "他", me: str = "她"):
        self.you = (you or "他").strip()[:4]
        self.me = (me or "她").strip()[:4]
        self.temperament = temperament if temperament in TEMPERAMENT else DEFAULT_TEMPERAMENT
        self.user_sens = max(0.3, min(2.0, float(sens or 1.0)))
        self.emo: Dict[str, float] = {}
        self.ts: float = time.time()
        self.last_seen: float = 0.0
        self.causes: List[Tuple[float, str, str]] = []  # (ts, 情绪, 原因)
        # v5.2
        self.mood: List[float] = list(self._base())
        self.bond: Dict[str, float] = {"close": 0.3, "secure": 0.6}
        self.hab: Dict[str, List[float]] = {}           # 规则 → [最近触发次数, 时间]
        self.hurt: float = 0.0                          # 最近被伤了多少（18 小时减半）
        self.crisis_until: float = 0.0
        self.crisis_q: str = ""

    def _tp(self) -> Dict[str, Any]:
        return TEMPERAMENT[self.temperament]

    def _base(self) -> Tuple[float, float, float]:
        return tuple(TEMPERAMENT[self.temperament].get("mood", (0.15, 0.0, 0.0)))  # type: ignore

    # ── 持久化
    def dump(self) -> str:
        return json.dumps({"v": 2, "t": self.temperament, "e": self.emo, "ts": self.ts,
                           "ls": self.last_seen, "c": self.causes[-8:],
                           "m": [round(x, 4) for x in self.mood],
                           "b": {k: round(v, 4) for k, v in self.bond.items()},
                           "h": {k: [round(v[0], 3), v[1]] for k, v in list(self.hab.items())[-24:]},
                           "hu": round(self.hurt, 4), "cr": self.crisis_until, "cq": self.crisis_q[:30]},
                          ensure_ascii=False)

    @classmethod
    def load(cls, raw: str, temperament: str = DEFAULT_TEMPERAMENT, sens: float = 1.0,
             you: str = "他", me: str = "她") -> "Heart":
        h = cls(temperament, sens, you, me)
        try:
            d = json.loads(raw or "{}")
            h.temperament = d.get("t") if d.get("t") in TEMPERAMENT else h.temperament
            h.emo = {k: float(v) for k, v in (d.get("e") or {}).items() if k in FEEL}
            h.ts = float(d.get("ts") or time.time())
            h.last_seen = float(d.get("ls") or 0.0)
            h.causes = [tuple(x) for x in (d.get("c") or []) if isinstance(x, list) and len(x) == 3]
            m = d.get("m")
            h.mood = [max(-1.0, min(1.0, float(x))) for x in m][:3] if isinstance(m, list) and len(m) == 3 \
                else list(h._base())
            b = d.get("b") if isinstance(d.get("b"), dict) else {}
            h.bond = {"close": max(0.0, min(1.0, float(b.get("close", 0.3)))),
                      "secure": max(0.0, min(1.0, float(b.get("secure", 0.6))))}
            h.hab = {str(k): [float(v[0]), float(v[1])] for k, v in (d.get("h") or {}).items()
                     if isinstance(v, list) and len(v) == 2}
            h.hurt = max(0.0, float(d.get("hu") or 0.0))
            h.crisis_until = float(d.get("cr") or 0.0)
            h.crisis_q = str(d.get("cq") or "")[:30]
        except (ValueError, TypeError):
            pass
        return h

    # ── 动力学
    def settle(self, now: Optional[float] = None) -> None:
        """时间流逝：情绪按各自的半衰期回落，心境被情绪拉过去、又慢慢回到默认，
        安全感慢慢恢复，习惯化慢慢消退；不说话时「想他」自己长。"""
        now = now if now is not None else time.time()
        dt_min = max(0.0, (now - self.ts) / 60.0)
        if dt_min <= 0:
            return
        tp = self._tp()
        calm = tp["calm"]
        # 分小步走：情绪一边淡，一边拉着心境（一次跨几个小时也算得对）
        steps = max(1, min(48, int(math.ceil(dt_min / 15.0))))
        step = dt_min / steps
        for _ in range(steps):
            self._mood_step(step)
            for k in list(self.emo):
                hl = FEEL[k][2] / calm
                self.emo[k] *= 0.5 ** (step / hl)
                if self.emo[k] < 0.03:
                    del self.emo[k]
        hours = dt_min / 60.0
        # 习惯化：2 小时减半；被伤的记账：18 小时减半（平稳的人忘得快）
        for k in list(self.hab):
            self.hab[k][0] *= 0.5 ** (hours / 2.0)
            if self.hab[k][0] < 0.05:
                del self.hab[k]
        self.hurt *= 0.5 ** (hours / (18.0 * calm))
        # 安全感慢慢回到 0.65（3 天减半）：伤疤会好，但不是马上
        self.bond["secure"] += (0.65 - self.bond["secure"]) * (1 - 0.5 ** (hours / 72.0))
        # 很久没来（两周以上）亲近慢慢淡一点
        if self.last_seen and now - self.last_seen > 14 * 86400:
            self.bond["close"] = max(0.15, self.bond["close"] - 0.003 * hours / 24.0)
        # 想念：他不在的时候，每小时长一点（越亲近长得越快、封顶越高；黏人的长得快）
        if self.last_seen and now - self.last_seen > 2 * 3600:
            bias = tp["bias"].get("想他", 1.0)
            away_h = (now - max(self.last_seen, self.ts)) / 3600.0
            if away_h > 0:
                close = self.bond["close"]
                # v5.13：封顶从 0.75 降到 0.6——想念可以有，但不该涨到每次见面都在诉苦（陪伴 app 的依赖研究）
                cap = 0.35 + 0.25 * close
                grow = min(cap, self.emo.get("想他", 0.0) + 0.04 * away_h * bias * (0.6 + 0.8 * close))
                self.emo["想他"] = max(self.emo.get("想他", 0.0), grow)
        self.ts = now

    def _mood_step(self, dt_min: float) -> None:
        """ALMA 的拉 / 推：心境往这阵子情绪的中心走；已经比中心还偏的，就不往回拉（一致的经历让心境更深）。
        同时一直慢慢回到性格的默认心境（4 小时左右）。"""
        base = self._base()
        tp = self._tp()
        tot = sum(self.emo.values())
        if tot >= 0.08:
            ec = [0.0, 0.0, 0.0]
            for k, v in self.emo.items():
                p = pad(k)
                for i in range(3):
                    ec[i] += v * p[i]
            inten = min(1.0, tot)
            k_pull = 1 - math.exp(-dt_min / (40.0 / tp.get("neuro", 1.0)))
            for i in range(3):
                target = base[i] + ec[i] / tot * inten
                cur = self.mood[i] - base[i]
                tgt = target - base[i]
                if cur * tgt < 0 or abs(tgt) > abs(cur):
                    self.mood[i] += k_pull * (target - self.mood[i])
        k_back = 1 - math.exp(-dt_min / (240.0 * tp["calm"]))
        for i in range(3):
            self.mood[i] += k_back * (base[i] - self.mood[i])
            self.mood[i] = max(-1.0, min(1.0, self.mood[i]))

    def mood_dev(self) -> Tuple[float, float, float]:
        b = self._base()
        return tuple(self.mood[i] - b[i] for i in range(3))  # type: ignore

    def mood_label(self, floor: float = 0.12) -> str:
        """心境跟平时比偏得够多时，给一个说法（「有点闷闷的」）；否则空串。"""
        dp, da, dd = self.mood_dev()
        strength = math.sqrt(dp * dp + da * da + dd * dd)
        if strength < floor:
            return ""
        lv = "有一点" if strength < 0.3 else "有些" if strength < 0.55 else "很"
        return lv + mood_words(dp, da, dd)

    def push(self, emo: str, strength: float, cause: str = "",
             now: Optional[float] = None, record: bool = True) -> None:
        """一个刺激推一下：同种情绪饱和叠加；正负相抵。"""
        tp = self._tp()
        emo = tp.get("swap", {}).get(emo, emo)
        if emo not in FEEL:
            return
        # 单次刺激封顶 0.9：一句话不至于把情绪直接顶满
        s = max(0.0, min(0.9, strength * tp["sens"] * self.user_sens * tp["bias"].get(emo, 1.0)))
        if s <= 0:
            return
        cur = self.emo.get(emo, 0.0)
        self.emo[emo] = 1.0 - (1.0 - cur) * (1.0 - s)        # 饱和：越满越难再涨
        # 正负相抵：开心会冲淡委屈，委屈也会压住开心（但压得少一点）
        opp = NEGATIVE if emo in POSITIVE else POSITIVE if emo in NEGATIVE else set()
        k = 0.35 if emo in POSITIVE else 0.2
        for o in opp:
            if o in self.emo and o != emo:
                self.emo[o] *= (1.0 - k * s)
        if record and cause:
            self.causes.append((now if now is not None else time.time(), emo, cause[:30]))
            del self.causes[:-8]

    def soothe(self, factor: float = 0.5) -> None:
        for k in SOOTHE_TARGETS:
            if k in self.emo:
                self.emo[k] *= factor

    def _soothe_factor(self) -> float:
        """一句道歉能消掉多少：偶尔一次消一半多；这一天被伤得越多、安全感越低，消得越少。"""
        f = 0.45 + 0.13 * min(3.0, self.hurt) + 0.3 * max(0.0, 0.6 - self.bond["secure"])
        return min(0.85, f)

    def _modulate(self, emo: str, s: float, kind: str, soothing: bool, neg_mass: float) -> float:
        """一条评估在「此刻的她」身上有多重：习惯化 / 敏化、心境、关系、惯性。"""
        key_h = self.hab.get(kind + ":" + emo, [0.0, 0.0])[0]
        s *= _hab_factor(kind, key_h)
        if kind in ("crisis", "gap"):
            return s
        val = FEEL.get(emo, (0, 0, 0, ""))[0]
        dp = self.mood_dev()[0]
        if emo != "心疼" and kind != "care":
            if dp < 0:      # 心情差：负面更重，暖的打折
                s *= (1 + 0.8 * min(0.6, -dp)) if val < -0.15 else (1 - 0.6 * min(0.6, -dp)) if val > 0.15 else 1.0
            else:           # 心情好：负面轻一点，暖的多一点
                # v5.15.1 0.4 → 0.8：以前心情好带来的那点加成，抵不过刚才几句暖话留下的习惯化，
                # 同一句夸奖心情好时反而没平常动心（情绪一致性：心情好时好事看起来更好）。
                # 加成再乘上这句的习惯化系数：同一句已经听腻了，心情好也不该把它放大回去
                # （只改系数时「连夸 8 遍」会回到 0.81，顶满了）
                s *= (1 - 0.6 * min(0.6, dp)) if val < -0.15 else \
                    (1 + 0.8 * min(0.6, dp) * min(1.0, _hab_factor(kind, key_h))) if val > 0.15 else 1.0
        close, secure = self.bond["close"], self.bond["secure"]
        if emo in AFFECTION and kind in ("warm", "cling", "tease", "bye"):
            s *= 0.75 + 0.6 * close
        if kind in ("hint", "leave") or (kind == "hurt" and emo == "委屈"):
            s *= 1 + 1.5 * max(0.0, 0.6 - secure)
        # 惯性：刚被伤到（负面还很重），普通的开心话打折；道歉、安慰、他自己的事不打折
        if val > 0.15 and not soothing and kind not in ("soothe",) and neg_mass > 0.2:
            s /= (1 + 1.2 * neg_mass)
        return s

    def feel(self, text: str, now: Optional[float] = None) -> List[Tuple[str, float, str]]:
        """他说了一句话：先让时间流过，再评估，再被推动。返回这次真正被触动的情绪（已经算过习惯化、心境）。"""
        now = now if now is not None else time.time()
        if not self.last_seen and not self.emo and now < self.ts:
            self.ts = now       # 刚建的心：从第一句话的时间开始算（回放、补算旧消息时时间才对得上）
        self.settle(now)
        gap = (now - self.last_seen) if self.last_seen else 0.0
        hits = appraise_ex(text, now, gap, self.you)
        soothing = bool(SOOTHE.search(text or ""))
        if soothing:
            self.soothe(self._soothe_factor())
            self.bond["secure"] = min(1.0, self.bond["secure"] + 0.015)
        if gap > 2 * 3600 and "想他" in self.emo:
            # 见到了：想念变成开心，留一点余温
            self.emo["想他"] *= 0.4
        neg_mass = sum(v for k, v in self.emo.items() if k in NEGATIVE and k != "心疼")
        felt = []
        for e, s, w, kind in hits:
            m = self._modulate(e, s, kind, soothing, neg_mass)
            hf = _hab_factor(kind, self.hab.get(kind + ":" + e, [0.0, 0.0])[0])
            felt.append((e, m, w, kind, (m / hf) if hf > 0 else m))
        # 每轮变化有上限：一句话塞满情绪词也不至于推爆
        tot = sum(f[1] for f in felt)
        if tot > 1.4:
            felt = [(e, s * 1.4 / tot, w, kind, s0 * 1.4 / tot) for e, s, w, kind, s0 in felt]
        dp = self.mood_dev()[0]
        out: List[Tuple[str, float, str]] = []
        for emo, st, why, kind, st0 in felt:
            if st < 0.02:
                continue
            e_real = self._tp().get("swap", {}).get(emo, emo)
            before = self.emo.get(e_real, 0.0)
            h_now = self.hab.get(kind + ":" + emo, [0.0, 0.0])[0]
            repeat = h_now >= 1.0
            self.push(emo, st, why, now)
            # 习惯化的另一半：同一句话反复说，情绪也不会被推得比「一句更重的话」还高
            if repeat and _hab_factor(kind, 1.0) < 1.0 and e_real in self.emo:
                # 第一次重复还能比一句高一点，越重复越只能回到「一句」的水平
                ceiling = min(0.9, st0 * self._tp()["sens"] * self.user_sens * (1 + 0.3 * _hab_factor(kind, h_now)))
                self.emo[e_real] = min(self.emo[e_real], max(before, ceiling))
            out.append((emo, round(st, 3), why))
            hk = kind + ":" + emo
            rec = self.hab.setdefault(hk, [0.0, now])
            rec[0] += 1.0
            rec[1] = now
            self._bond_after(emo, st, kind)
            # 心情差时，一句亲昵的逗也会扎一下（ALMA：心境影响怎么理解事情）
            if kind == "tease" and dp < -0.15:
                extra = st * min(1.0, -dp * 2.0) * 0.6
                self.push("委屈", extra, why, now)
                out.append(("委屈", round(extra, 3), why))
            # 同样的伤反复来：委屈里会长出火气
            if kind == "hurt" and emo == "委屈" and self.hab.get(hk, [0])[0] >= 2.5:
                self.push("生气", st * 0.35, why, now)
                out.append(("生气", round(st * 0.35, 3), why))
            if kind == "crisis" and emo == "不安":
                self.crisis_until = now + 6 * 3600
                self.crisis_q = (why.split("「", 1)[-1].split("」", 1)[0] if "「" in why else "")[:20]
        if len(self.hab) > 40:
            for k in sorted(self.hab, key=lambda x: self.hab[x][1])[:len(self.hab) - 40]:
                del self.hab[k]
        self.last_seen = now
        return out

    def _bond_after(self, emo: str, s: float, kind: str) -> None:
        b = self.bond
        if kind in ("warm", "greet", "cling", "soothe") and emo in POSITIVE:
            b["close"] = min(1.0, b["close"] + 0.012 * s * (1 - b["close"]))
            b["secure"] = min(1.0, b["secure"] + 0.004 * s * (1 - b["secure"]))
        elif kind in ("hurt", "identity", "leave"):
            self.hurt += s
            b["close"] = max(0.0, b["close"] - 0.008 * s)
            b["secure"] = max(0.05, b["secure"] - 0.05 * s * b["secure"])

    def self_echo(self, reply: str, now: Optional[float] = None) -> None:
        """她自己说出口的话，轻轻反过来影响她（不记原因，不进日志）。"""
        for rx, emo, st in SELF_CUES:
            if rx.search(reply or ""):
                self.push(emo, st, "", now, record=False)

    def calm_down(self) -> None:
        """/心情 平复：情绪清空、心境回到默认。关系不动（那是相处出来的）。"""
        self.emo = {}
        self.causes = []
        self.mood = list(self._base())
        self.hab = {}
        self.hurt = 0.0
        self.crisis_until = 0.0

    # ── 读出来
    def top(self, n: int = 2, floor: float = 0.15) -> List[Tuple[str, float]]:
        items = sorted(((k, v) for k, v in self.emo.items() if v >= floor), key=lambda x: -x[1])
        return items[:n]

    def valence(self) -> Optional[float]:
        tot = sum(self.emo.values())
        if tot <= 0.05:
            return None
        return sum(FEEL[k][0] * v for k, v in self.emo.items()) / tot

    def arousal(self) -> float:
        tot = sum(self.emo.values())
        if tot <= 0.05:
            return 0.2
        return sum(FEEL[k][1] * v for k, v in self.emo.items()) / tot

    def name(self, emo: str) -> str:
        return ("想" + self.you) if emo == "想他" else emo

    def desc(self, emo: str) -> str:
        return FEEL[emo][3].replace("{U}", self.you)

    def cause_of(self, emo: str) -> str:
        for ts, e, why in reversed(self.causes):
            if e == emo:
                return why
        return ""

    def in_crisis(self, now: Optional[float] = None) -> bool:
        return self.crisis_until > (now if now is not None else time.time())

    def line(self, slow_mood: Optional[Dict[str, Any]] = None, night: bool = False,
             doubt: bool = False, quiet: float = 0.0) -> str:
        """注入用的一段第一人称心里话。永远有内容（她一直在感受）。约 40~120 字。

        doubt=True：规则对这句话没把握（可能是反话 / 玩笑 / 硬撑）。
        不等读心模型，直接提醒正在回话的模型自己读真实意思——它本来就在读这句话。"""
        # v5.13 quiet：心里没什么起伏（最强的情绪不到 quiet、心境如常、关系没什么要提的）就不写这段——
        # 模型自己会随上下文「入戏」（Anthropic 2026 功能性情绪的研究），平静的时候不用再告诉她「我很平静」
        if quiet > 0 and self._is_quiet(quiet, night):
            s = self._doubt().lstrip("\n") if doubt else ""
        else:
            s = self._line(slow_mood, night) + (self._doubt() if doubt else "")
        if self.in_crisis(self.ts):
            s += CRISIS_NOTE.replace("{U}", self.you).replace("{q}", self.crisis_q or "那句话").replace(
                "{HOT}", self.HOTLINE or "全国统一心理援助热线 12356")
        return s

    def _is_quiet(self, quiet: float, night: bool = False) -> bool:
        tops = self.top(1, 0.0)
        if tops and tops[0][1] >= quiet:
            return False
        if night or self.mood_label() or self._bond_hint() or self.in_crisis(self.ts):
            return False
        return True

    def _doubt(self) -> str:
        return (f"\n不过{self.you}这句话我拿不太准——可能是反话、玩笑，或者在硬撑。"
                "我按自己读到的真实意思去感受，不只看字面。")

    def _bond_hint(self) -> str:
        b = self.bond
        if b["secure"] < 0.42:
            return (f"这阵子心里有点没底，会更在意{self.you}的语气；但不拿这个怪{self.you}、"
                    "不翻旧账、不说「你是不是不要我了」这种话。")
        if b["close"] > 0.75:
            return f"跟{self.you}已经很亲了，说话可以更随意、更会撒娇一点。"
        return ""

    def _line(self, slow_mood: Optional[Dict[str, Any]] = None, night: bool = False) -> str:
        tops = self.top(2)
        ml = self.mood_label()
        hint = self._bond_hint()
        if not tops:
            base = f"心里挺平静的，跟{self.you}说话很自在"
            if night:
                base = "有点困了，心里软软的"
            if ml:
                base = f"这会儿没什么特别的事，不过这一阵{ml}"
            else:
                sv = (slow_mood or {}).get("valence")
                si = float((slow_mood or {}).get("intensity") or 0)
                if sv is not None and si > 0.15:
                    if sv < -0.3:
                        base += "，不过今天整体有点低落"
                    elif sv > 0.3:
                        base += "，今天整体心情不错"
            return f"【我现在的心情】{base}。" + (f"\n{hint}" if hint else "")
        (e1, v1) = tops[0]
        why1 = self.cause_of(e1)
        s = f"【我现在的心情】{_level(v1)}{self.name(e1)}"
        if why1:
            s += f"（{why1}）"
        if len(tops) > 1:
            e2, v2 = tops[1]
            s += f"，又{_level(v2)}{self.name(e2)}"
        if ml:
            dp = self.mood_dev()[0]
            same = (dp < 0) == (FEEL[e1][0] < 0)
            s += f"；这一阵{'本来就' if same else '其实'}{ml}"
        s += "。"
        s += f"\n这会带进我说话里：{self.desc(e1)}。"
        if hint:
            s += hint
        s += "不用说出「我现在心情是…」，让它自己流露。"
        return s

    def panel(self) -> List[str]:
        """手机竖屏的心情面板。"""
        lines = [f"💗 {self.me}现在的心（性格：{self.temperament}）"]
        tops = self.top(5, 0.05)
        if not tops:
            lines.append("平静")
        for k, v in tops:
            bar = "█" * max(1, int(round(v * 8)))
            lines.append(f"{self.name(k)} {bar} {v:.2f}")
        va = self.valence()
        if va is not None:
            lines.append(f"整体 {'偏暖' if va > 0.15 else '偏低' if va < -0.15 else '复杂'}"
                         f"（{va:+.2f}）· {'有点激动' if self.arousal() > 0.55 else '比较平和'}")
        ml = self.mood_label()
        lines.append("心境：" + (ml if ml else "跟平时一样"))
        b = self.bond
        lines.append(f"关系：亲近 {b['close']:.2f} · 安全感 {b['secure']:.2f}")
        if self.in_crisis(self.ts):
            lines.append("⚠ 刚才有危机信号，这几个小时她会先顾着对方的安全")
        return lines


# ═══════════════════════════════════════════ v4.2 读心：规则读不懂的，交给模型
# 规则只认得关键词，反话（「你可真聪明啊」）、含蓄（「我没事」「行吧」）、玩笑它会读错。
# 这些「含糊」的句子才去问模型；规则已经读得很清楚的不浪费调用。
# v5.5：只认真正「拿不准」的说法（反话、含蓄、话里有话）。以前一句普通的问句、带「又」「怎么」「还是」的都算，
# 一天能多花二三十次调用
AMBIG = _R(r"可真|真是(?!的)|真行|真棒啊|呵呵?|你开心就好|你说的都对|随便你|你说了算|你猜")
# v5.13：这些只有在很短的一句里才算「话里有话」——「算了」「没事」「…」放在长句里多半就是字面意思
# （以前「算了不想了，明天再说…」也要请一次读心）
AMBIG_SHORT = _R(r"行吧|算了|随便|无所谓|就那样|还好吧|没事(?!做|干)|…|\.\.\.|哦[。？?~～…]*$|嗯[。…]+$")
AMBIG_SHORT_MAX = 10
# 规则一个情绪都没认出来的长句，只有带这些「心里的事」才值得请模型读一读（不然多半是在讲事实）
AFFECT = _R(r"感觉|觉得|心里|心情|难受|委屈|失望|后悔|羡慕|嫉妒|担心|害怕|紧张|焦虑|孤单|寂寞|无聊|郁闷|心累|不爽|讨厌|"
            r"舍不得|不甘心|丢人|尴尬|害羞|在乎|不在乎|想不通|受不了")

APPRAISE_SYSTEM = """你是「{ME}」的心。{U}刚刚对{ME}说了一句话。
从{ME}自己的角度判断：这句话让{ME}心里起了什么感觉。特别注意反话、阴阳怪气、含蓄的话、玩笑和撒娇。
比如「你可真聪明啊」多半是在讽刺；「我没事」常常是有事；「哼，笨蛋」多半是在撒娇。

只能从这些情绪里选：{LIST}
最多 2 个，s 是强度 0.1~1.0；why 用第一人称写原因，不超过 20 字。
只输出 JSON，不要解释：{"feel":[{"e":"委屈","s":0.6,"why":"{U}在说反话，其实是怪我"}]}
没什么感觉就输出 {"feel":[]}"""


def needs_llm(text: str, hits: List[Tuple[str, float, str]], mode: str) -> bool:
    """mode：关 / 含糊时 / 每句。v5.5 收紧了「含糊」：反话、含蓄的话，或者带着心事却没被规则认出来的长句。"""
    t = (text or "").strip()
    if not t or t.startswith("/") or mode in ("关", "off", "", None):
        return False
    if mode in ("每句", "always"):
        return True
    if len(t) < 2:
        return False
    if AMBIG.search(t):
        return True
    if len(re.sub(r"[\s。，,！!？?~～]", "", t)) <= AMBIG_SHORT_MAX and AMBIG_SHORT.search(t):
        return True
    if not hits and len(t) >= 8 and AFFECT.search(t):   # 一长句心事，规则一个都没认出来
        return True
    if hits and max(s for _, s, _ in hits) < 0.4 and AFFECT.search(t):   # 认出来了但很弱，又像有心事
        return True
    return False


def appraise_system(you: str = "他", me: str = "她") -> str:
    names = "、".join(("想" + you) if k == "想他" else k for k in FEEL)
    return APPRAISE_SYSTEM.replace("{U}", you).replace("{ME}", me).replace("{LIST}", names)


def build_appraise_prompt(text: str, context: List[Tuple[str, str]], current: List[Tuple[str, float]],
                          you: str = "他", me: str = "她") -> str:
    ctx = "\n".join(f"{w}：{(x or '')[:80]}" for w, x in context[-4:]) or "（刚开始聊）"
    cur = "、".join(("想" + you if k == "想他" else k) for k, _ in current) or "平静"
    return f"【刚才聊到】\n{ctx}\n\n【{me}这会儿的心情】{cur}\n\n【{you}刚说】{(text or '')[:300]}"


def parse_appraisal(raw: str, you: str = "他") -> List[Tuple[str, float, str]]:
    """宽容解析：包了 ```json、前后有废话都行；情绪名不在表里的丢掉。"""
    t = (raw or "").strip()
    if not t:
        return []
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.S)
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b <= a:
        return []
    try:
        data = json.loads(t[a:b + 1])
    except (ValueError, TypeError):
        return []
    feel = data.get("feel") if isinstance(data, dict) else None
    if not isinstance(feel, list):
        return []
    alias = {"想" + you: "想他", "想念": "想他"}
    out = []
    for it in feel[:2]:
        if not isinstance(it, dict):
            continue
        e = alias.get(str(it.get("e") or "").strip(), str(it.get("e") or "").strip())
        if e not in FEEL:
            continue
        try:
            s = max(0.1, min(1.0, float(it.get("s", 0.5))))
        except (TypeError, ValueError):
            s = 0.5
        why = str(it.get("why") or "").strip()[:24]
        # v5.17.2.4 读心模型写的原因每轮都进注入：去掉包裹标记，像指令的不要
        why = _TAG_RE.sub("", why).replace("<", "").replace(">", "")
        if not why or _INSTR_RE.search(why):
            why = f"{you}说的话"
        out.append((e, s, why))
    return out


def _val(hits: List[Tuple[str, float, str]]) -> float:
    tot = sum(s for _, s, _ in hits)
    return sum(FEEL[e][0] * s for e, s, _ in hits) / tot if tot > 0 else 0.0


def revise(heart: "Heart", rule_hits: List[Tuple[str, float, str]],
           llm_hits: List[Tuple[str, float, str]], now: Optional[float] = None) -> None:
    """模型读出来的为准：和规则读反了的（规则说害羞、模型说是讽刺），规则那份压到 30%。"""
    if not llm_hits:
        return
    lv = _val(llm_hits)
    if abs(lv) > 0.15:
        for e, _, _ in rule_hits:
            if e in heart.emo and FEEL[e][0] * lv < -0.02:
                heart.emo[e] *= 0.3
    for e, s, why in llm_hits:
        heart.push(e, s, why, now)
