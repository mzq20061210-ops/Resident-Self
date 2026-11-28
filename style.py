"""v5.6 说话风格与对话策略：她怎么说话、这一句该怎么接。

三层，都不调模型：
- 风格（稳定，进系统提示，提示缓存照样命中）：内置两套（自然 / 群聊）+ 你自己写的 style.md
- 这一句怎么接（每轮变，进本轮临时消息，一行）：本地判断对方这句是在玩梗、敷衍、夸她、损她、
  认真求助、心里难受、问她不懂的东西……给出这一句的接法和字数
- 回复把关（发出去之前）：去掉「希望对你有帮助」这类套话和禁用词、去掉列表和加粗、
  群聊里不分段；她决定不接话时整条不发

另外两件「会学」的事（按会话分开，存在库里）：
- 群里的梗词：好几个人都在说、说了好几遍的短词，她顺手能复读
- 接梗管不管用：她接梗之后大家笑了还是问「？」，记下来，冷场多了就少玩梗、好好说话

这些都是她心里的分寸，注入里写明「不说出来、不解释」。
"""

from __future__ import annotations

import json
import math
import re
import time
from typing import Any, Dict, List, Optional, Tuple

try:
    from .textutil import STOP_WORDS, content_len, memorable, norm_text, safe_text, looks_like_instruction, mask_private
except ImportError:  # pragma: no cover
    from textutil import (STOP_WORDS, content_len, memorable, norm_text, safe_text,  # type: ignore
                          looks_like_instruction, mask_private)


# ══════════════════════════════════════════════ 内置风格（通用，不带任何具体人设）
PRESET_TEXT: Dict[str, str] = {
    "自然": (
        "【我怎么说话】像平时发消息那样：默认一两句，最多四句；不列点、不分小标题、不总结、不写小作文。"
        "句子要完整通顺，谁做了什么说清楚，不前言不搭后语。先接住{U}上一句，再说我自己的。"
        "能认同就认同，能体谅就体谅；偶尔可以调侃、吐槽、开玩笑地回嘴。{INSULT}"
        "{U}认真求助或者心里难受时，收起玩笑，简短认真地说。不懂的事就问，不装懂。"
    ),
    "群聊": (
        "【我在群里怎么说话】像群里随手打字：默认一句，最多三句，不分段、不列点、不总结、不写小作文。"
        "开口前先看清这句是谁对谁说的、想干嘛，跟我有没有关系；没必要接就不接，准确比接梗重要。"
        "有我不明白的事、不认识的梗，就直接问，别硬接导致冷场。"
        "有人说离谱的话、玩梗，我不分析、不讲道理、不证明对方错，用一句短的接住：敷衍一下、反问一句、"
        "抓对方话里的一个词复读，或者用夸张的比喻；顺手用群里大家常说的词。"
        "吐槽要有分寸，幽默地点出不对劲的地方，不带刺硬顶，不连着反驳。"
        "{INSULT}"
        "有人认真求助或者情绪低落，收起玩笑，简短认真地说。"
    ),
}
PRESET_TAIL = "（这些是我心里的分寸，不说出来、不解释、不提「策略」。）"

# v5.6.1 被骂了怎么办（配置 when_insulted）。默认骂回去：被骂了不忍着，不讲道理，不说「请你尊重我」
INSULT_OPTIONS = ("骂回去", "怼回去", "讲道理")
INSULT_STABLE = {
    "骂回去": "有人骂我、侮辱我或我在乎的人，我就骂回去，不忍着、不讲道理、不说「请你尊重我」这种话；"
             "只是损我两句，就阴阳怪气地怼回去。",
    "怼回去": "有人骂我、侮辱我或我在乎的人，我就不客气地怼回去，可以阴阳怪气、可以呛人，但不带脏字。",
    "讲道理": "被人损了先轻轻回一句；有人真骂人、侮辱我或我在乎的人，就认真说清楚这样我不舒服，不骂回去，也不讨好。",
}
# 骂回去 / 怼回去 的分寸：骂的是他这个人和他说的话，不扩大到别的
INSULT_LIMIT = ("骂只骂他这个人和他说的话：不骂家人，不拿地域、民族、性别、性取向、残疾、疾病开刀，不威胁人；"
                "他道歉了或者不骂了就收，不记仇。")

# 套话：不管哪套风格都不该出现在聊天里
GENERIC_BANNED = ["希望对你有帮助", "希望能帮到你", "希望这些建议", "如果你还有其他问题", "如果还有什么需要",
                  "有什么我可以帮你的", "有什么需要随时告诉我", "有问题随时告诉我", "作为一个AI", "作为一个人工智能", "作为一个语言模型",
                  "作为AI", "我只是一个AI", "我只是一个程序", "总的来说，", "总而言之", "综上所述"]

# ══════════════════════════════════════════════ 这一句怎么接
# 模式 → (说明, 自然的字数, 群聊的字数, 是否不分段)
MODES: Dict[str, Tuple[str, int, int, bool]] = {
    "crisis": ("这时候不开玩笑、不接梗，认真陪着{U}，不限字数", 0, 0, False),
    "low": ("{U}心里不好受：收起玩笑，先接住{U}，说人话，短一点", 80, 60, False),
    "boundary": ("{U}一直在骂我", 60, 40, True),
    "hurt": ("{U}在损我", 40, 25, True),
    "ask": ("「{term}」我不知道是什么，记忆里也没有：直接问{U}，别装懂、别硬接", 30, 20, True),
    "help": ("{U}在认真问事：可以先嫌麻烦一句，再简短说清楚；拿不准的不编", 120, 80, False),
    "praised": ("{U}在夸我：得意一下或者嘴硬一下就好", 40, 20, True),
    "sweet": ("{U}在撒娇、说想我：甜一点接住，可以害羞也可以嘴硬", 50, 30, True),
    "meh": ("{U}回得很敷衍：敷衍回去，或者顺手换个话题，别追问", 20, 12, True),
    "meme": ("{U}在玩梗、说离谱的话：别分析、别讲道理、别解释，一句短的接住——反问、复读{U}的词，或者夸张一下",
             30, 20, True),
    "chat": ("顺着{U}的话接，能认同就认同，可以顺手抛个小话题", 60, 30, False),
}

_Q = re.compile(r"[？?]|吗[。！!~～]*$|呢[。！!~～]*$")
_HELP = re.compile(r"怎么(?!样了|了|回事儿?$)|如何|为什么|为啥|推荐|帮我|教我|教教我|哪个好|哪个更|哪款|哪家|哪种|选哪个|区别|多少钱|怎么办|"
                   r"有什么办法|求助|请问|能不能帮|值不值|该不该|要不要买")
_ABOUT_HER = re.compile(r"^(你|您)(喜欢|会|觉得|在|是不是|有没有|想|要|爱|怕|能|可以|多大|几岁|叫什么)")
_ASK_TERM = [re.compile(r"(?:^|[，,。！!？?\s])([^\s，,。！!？?]{2,12}?)(?:是什么梗|是啥梗|是什么意思|啥意思|是什么|是啥|是谁)"),
             re.compile(r"什么是([^\s，,。！!？?]{2,12})"),
             re.compile(r"([^\s，,。！!？?]{2,12})(?:这个梗|这梗)")]
_LAUGH = re.compile(r"哈哈|hhh|233|笑死|绷不住|蚌埠住|笑不活|乐死|草$|^草|😂|🤣|xswl|233")
_MEME = re.compile(r"v我\d+|疯狂星期四|典中典|^典$|急了|你无敌了|神了|离谱|抽象|绷|^6+$|^？+$|^\?+$|"
                   r"给我(变|复活|生|造)|笑嘻了|究极|赛博|哈基米|^啊对对对|^对对对|！！|!!")
_MEH = re.compile(r"^(嗯+|哦+|噢+|喔+|好+的?|行|彳亍|ok|OK|啊对对对|对对对|随便|是吧|也是|就这|就这\?|还行|一般般?)"
                  r"[。.!！~～]?$")
_PRAISE_EMO = {"害羞"}
_SWEET_EMO = {"心动", "黏"}


def strategy(text: str, kinds: List[Tuple[str, float, str, str]], *, hurt_total: float = 0.0,
             known: Optional[List[str]] = None, recalled: bool = True, slang: Optional[List[str]] = None
             ) -> Tuple[str, str]:
    """对方这句 → (模式, 不认识的词)。kinds 是 heart.appraise_ex 的结果 [(情绪, 强度, 原因, 类别)]。"""
    t = (text or "").strip()
    if not t or t.startswith("/"):
        return "chat", ""
    kset = {k for _, _, _, k in kinds}
    if "crisis" in kset:
        return "crisis", ""
    if any(k == "care" and s >= 0.4 for _, s, _, k in kinds):
        return "low", ""
    if any(k in ("hurt", "identity", "leave") and s >= 0.35 for _, s, _, k in kinds):
        return ("boundary" if hurt_total >= 1.6 else "hurt"), ""
    # 不认识的东西
    for rx in _ASK_TERM:
        mt = rx.search(t)
        if mt:
            term = mt.group(1).strip("「」“”\"'《》")
            term = re.sub(r"^(这个|那个|这|那|所以|那么|请问)", "", term)
            if content_len(term) >= 2 and not any(term in k or k in term for k in (known or []) if len(k) >= 2):
                if not recalled:
                    return "ask", term[:12]
            break
    if _HELP.search(t) and content_len(t) >= 2 and not _ABOUT_HER.search(t):
        return "help", ""
    emos = {e for e, s, _, k in kinds if k in ("warm", "cling") and s >= 0.3}
    if emos & _PRAISE_EMO:
        return "praised", ""
    if _MEH.match(t) or (len(t) <= 4 and "hint" in kset):
        return "meh", ""
    # 「在干嘛」「在吗」是来找我聊天，不是撒娇
    if emos & _SWEET_EMO and not _LAUGH.search(t) and not re.search(r"在干嘛|在吗|在不在|干嘛呢", t):
        return "sweet", ""
    has_slang = any(w and w in t for w in (slang or []))
    if (_LAUGH.search(t) or _MEME.search(t) or has_slang) and memorable(t) < 0.4:
        return "meme", ""
    return "chat", ""


# 被损 / 一直被骂时这一句怎么接，看配置
_INSULT_TURN = {
    ("hurt", "骂回去"): "阴阳怪气地怼回去，嘴别软",
    ("boundary", "骂回去"): "骂回去，别忍、别讲道理、别求{U}尊重我",
    ("hurt", "怼回去"): "阴阳怪气地怼回去，可以呛人，不带脏字",
    ("boundary", "怼回去"): "不客气地怼回去，呛回去，不带脏字",
    ("hurt", "讲道理"): "可以轻轻回嘴、自嘲一下或者打个夸张的比方，别真生气",
    ("boundary", "讲道理"): "不骂回去，也不讨好，认真说清楚这样我不舒服",
}


def limit_for(mode: str, group: bool, base: int = 0) -> int:
    """这一句最多多少字。base（配置 reply_max_chars）> 0 时按比例放大缩小。"""
    _, n_nat, n_grp, _ = MODES.get(mode, MODES["chat"])
    n = n_grp if group else n_nat
    if n and base > 0:
        ref = MODES["chat"][2 if group else 1]
        n = max(8, int(round(n * base / ref)))
    return n


def turn_line(mode: str, term: str, who: str, group: bool, limit: int, slang: Optional[List[str]] = None,
              silence_ok: bool = False, mood: str = "", insult: str = "骂回去") -> str:
    """注入用：这一句怎么接（一两行）。"""
    desc = MODES.get(mode, MODES["chat"])[0]
    if mode in ("hurt", "boundary"):
        how = _INSULT_TURN.get((mode, insult if insult in INSULT_OPTIONS else "骂回去"), "")
        desc = desc + "：" + how
        if insult != "讲道理":
            desc += "。" + INSULT_LIMIT
    desc = desc.replace("{U}", who).replace("{term}", safe_text(term))
    s = f"【这一句怎么接】{desc.rstrip('。')}" + (f"，{limit} 字以内" if limit else "") + "。"
    if mood:
        s += mood
    if slang and mode in ("meme", "chat", "meh", "praised", "hurt"):
        s += "\n群里最近常说：" + "、".join(f"「{safe_text(w)}」" for w in slang[:5]) + "（顺手能用就用，别硬塞）"
    if silence_ok and mode in ("meme", "meh", "chat"):
        s += "\n这句不一定要我接：没什么好说的，就只回「（不回）」。"
    return s


# ══════════════════════════════════════════════ style.md
_HEAD = re.compile(r"^\s*#{1,3}\s*(.+?)\s*$")
_SECTION_ALIAS = {"说话方式": "speak", "说话": "speak", "表达方式": "speak", "语气": "speak", "修辞": "speak",
                  "口头禅": "phrases", "常用语": "phrases", "常用短语": "phrases",
                  "对话策略": "strategy", "策略": "strategy", "接梗": "strategy",
                  "场景": "examples", "对话示例": "examples", "示例": "examples", "例子": "examples", "平时这样接": "examples",
                  "禁用": "banned", "禁用词": "banned", "不说": "banned", "八股": "banned",
                  "底线": "values", "价值观": "values", "世界观": "values", "需求": "values",
                  # v5.15：注入里显示的那几个标题（【我常说的】【我接话的办法】【我在乎的】）写回 style.md 时也认得
                  "常说": "phrases", "接话": "strategy", "在乎": "values"}


def parse_style(text: str) -> Dict[str, str]:
    """按二三级标题切段。认不出的标题并进「说话方式」。没有标题的整篇当说话方式。注释 <!-- --> 去掉。"""
    t = re.sub(r"<!--.*?-->", "", text or "", flags=re.S)
    out: Dict[str, List[str]] = {}
    cur = "speak"
    for line in t.splitlines():
        mt = _HEAD.match(line)
        if mt:
            name = re.sub(r"[：:（(].*$", "", mt.group(1)).strip()
            cur = next((v for k, v in _SECTION_ALIAS.items() if k in name), "speak")
            continue
        out.setdefault(cur, []).append(line)
    return {k: "\n".join(v).strip() for k, v in out.items() if "\n".join(v).strip()}


def banned_list(sections: Dict[str, str]) -> List[str]:
    raw = sections.get("banned", "")
    words = [w.strip(" -*•、，,。「」\"'") for w in re.split(r"[\n、，,；;]", raw)]
    return [w for w in words if 2 <= len(w) <= 30]


def build_stable(preset: str, sections: Dict[str, str], you: str, me: str, max_chars: int = 900,
                 insult: str = "骂回去") -> str:
    """进系统提示的那一块。只跟风格、style.md、配置有关，两轮之间一模一样（提示缓存能命中）。"""
    parts = []
    base = PRESET_TEXT.get(preset, "")
    if base:
        ins = INSULT_STABLE.get(insult, INSULT_STABLE["骂回去"])
        if insult != "讲道理":
            ins += INSULT_LIMIT
        parts.append(base.replace("{INSULT}", ins).replace("{U}", you))
    user = []
    for key, label in (("speak", "【我的说话方式】"), ("phrases", "【我常说的】"), ("strategy", "【我接话的办法】"),
                       ("values", "【我在乎的】"), ("examples", "【我平时这样接】")):
        v = sections.get(key)
        if v:
            user.append(label + "\n" + v)
    if user:
        body = "\n".join(user)
        room = max(200, max_chars - sum(len(p) for p in parts))
        if len(body) > room:
            body = body[:room].rsplit("\n", 1)[0] + "\n（后面的太长没放进来）"
        parts.append(safe_text(body))
    bl = banned_list(sections)
    if bl:
        parts.append("【我不说的话】" + "、".join(bl[:20]))
    if not parts:
        return ""
    return "\n".join(parts) + "\n" + PRESET_TAIL


# ══════════════════════════════════════════════ 回复把关
_SILENT = re.compile(r"^\s*[（(\[【<「]?\s*(不回|沉默|不接)\s*[）)\]】>」]?\s*[。.]?\s*$")
_SILENT_ANY = re.compile(r"[（(\[【<「]\s*(不回|沉默|不接)\s*[）)\]】>」]")
_LIST = re.compile(r"^\s*(?:\d+[.、)）]|[-*•·]|[一二三四五六七八九十]+[、.])\s+", re.M)
_SENT = re.compile(r"[^。！？!?~～\n]+[。！？!?~～]*\n?")


def is_silence(text: str) -> bool:
    return bool(_SILENT.match(text or ""))


def strip_banned(text: str, banned: List[str], cliche: bool = True) -> Tuple[str, List[str]]:
    """v5.17.2 记进最近原话 / 原话存档之前：含禁用词、套路句式（沈策风）的句子拿掉。
    返回 (剩下的, 命中了什么)。有代码块、链接的不动。"""
    t = text or ""
    if not t or "```" in t or "http" in t:
        return t, []
    words = [w for w in (GENERIC_BANNED + list(banned or [])) if w]
    hits: List[str] = []
    keep = []
    for s in _SENT.findall(t):
        hw = [w for w in words if w.lower() in s.lower()]
        hc = _cliche(s) if cliche else []
        if hw or hc:
            hits += [x for x in hw + hc if x not in hits]
        else:
            keep.append(s)
    if not hits:
        return t, []
    return "".join(keep).strip(), hits[:6]


def _cliche(s: str) -> List[str]:
    try:
        from .persona import cliche_hits
    except ImportError:  # pragma: no cover
        from persona import cliche_hits  # type: ignore
    return cliche_hits(s)


def guard(text: str, *, banned: List[str], limit: int, level: str, silence_ok: bool, one_line: bool,
          cliche: bool = False) -> Tuple[Optional[str], List[str]]:
    """发出去之前把一下关。返回 (要发的字 / None = 这次不发, 做了什么)。

    轻：去套话和禁用词、去 Markdown 加粗和标题、群聊里去列表并成一行；她决定不接就不发
    严：再加上超字数的话在句子边界截短（有代码块、链接的不动）"""
    notes: List[str] = []
    t = text or ""
    if level in ("关", "off", ""):
        return t, notes
    if _SILENT.match(t):
        if silence_ok:
            return None, ["不接话"]
        return "嗯", ["不接话（这里不能不回）"]
    if _SILENT_ANY.search(t):
        t = _SILENT_ANY.sub("", t).strip()
        notes.append("去掉了不接话标记")
    if "```" in t or "http" in t:
        return t, notes
    words = [w for w in (GENERIC_BANNED + list(banned or [])) if w]
    if words or cliche:
        sents = _SENT.findall(t)
        keep = [s for s in sents if not any(w.lower() in s.lower() for w in words) and not (cliche and _cliche(s))]
        if keep and len(keep) < len(sents):
            notes.append(f"去掉了 {len(sents) - len(keep)} 句套话")
            t = "".join(keep).strip()
        elif sents and not keep:
            # v5.17.2 句句都中：删完就没了，照发（auto_capture 那边已经交给后台改过一次；改不出来才走到这）
            notes.append("整条都是套话")
    t2 = re.sub(r"\*\*(.+?)\*\*", r"\1", t)
    t2 = re.sub(r"^\s*#{1,6}\s*", "", t2, flags=re.M)
    if one_line:
        t2 = _LIST.sub("", t2)
        lines = [l.strip() for l in t2.splitlines() if l.strip()]
        if len(lines) > 1:
            joined = ""
            for l in lines:
                if joined and not re.search(r"[。！？!?~～，,…）)」]$", joined):
                    joined += "，"
                joined += l
            t2 = joined
            notes.append("并成了一段")
    if t2 != t and "并成了一段" not in notes:
        notes.append("去掉了格式")
    t = t2.strip()
    if level == "严" and limit and len(t) > limit * 1.5:
        cut = t[: int(limit * 1.3)]
        m_ = max(cut.rfind(c) for c in "。！？!?~～")
        if m_ >= limit * 0.4:
            t = cut[: m_ + 1]
            notes.append(f"截短到 {len(t)} 字")
    return (t or text), notes


# ══════════════════════════════════════════════ 会学的：群里的梗词、接梗管不管用
_TOKEN_SPLIT = re.compile(r"[\s，,。.！!？?、；;：:…~～\"'“”‘’（）()\[\]【】《》<>@#]+")
_BAD_TOKEN = re.compile(r"^\d+$|^[a-z]$|http|www|\.com|^@|\[CQ")
_COMMON = set(STOP_WORDS) | {"什么", "怎么", "这个", "那个", "就是", "没有", "可以", "我们", "你们", "他们", "知道", "觉得",
                             "现在", "今天", "明天", "昨天", "一下", "真的", "还是", "然后", "所以", "因为", "但是",
                             "不是", "是不是", "好的", "哈哈", "哈哈哈", "嗯嗯", "啊啊"}
_LAUGHED = re.compile(r"哈哈|hhh|233|笑死|绷不住|蚌埠住|草|😂|🤣|xswl|乐|6+|神了|有点东西|你无敌了")
_CONFUSED = re.compile(r"^[？?]+$|^啥|什么意思|没懂|看不懂|听不懂|你在说什么|答非所问|不好笑|好冷|尬|无聊|没意思")


class SessionStyle:
    """一个会话（一个群 / 一段私聊）学到的东西。"""

    MAX = 800

    def __init__(self) -> None:
        self.words: Dict[str, List[Any]] = {}      # 词 → [次数（会衰减）, 最近一次, [说过的人]]
        self.banned: List[str] = []                # /风格 忘梗 的
        self.fb: Dict[str, List[float]] = {}       # 模式 → [好, 冷]
        self.last: Tuple[str, float] = ("", 0.0)   # 她上一句用的模式、什么时候
        self.dirty = False

    # ── 梗词
    def observe(self, sender: str, text: str, now: Optional[float] = None, privacy: Optional[List[str]] = None) -> None:
        now = now if now is not None else time.time()
        t = (text or "").strip()
        if not t or t.startswith("/") or len(t) > 80 or looks_like_instruction(t):
            return
        if mask_private(t) != t or any(w and w in t for w in (privacy or [])):
            return
        # 中文不分词：每一段取 2~5 字的所有片段（同一句里重复的只算一次），谁说的、说了几遍都记着；
        # 够格的时候再挑「最长的那个」（「典中典」而不是「典中」「中典」）
        cands = set()
        for tok in _TOKEN_SPLIT.split(t.lower()):
            tok = tok.strip()
            if not tok:
                continue
            if re.fullmatch(r"[a-z0-9]+", tok):
                if 2 <= len(tok) <= 10:
                    cands.add(tok)
                continue
            tok = tok[:30]
            for L in range(2, 6):
                for i in range(0, len(tok) - L + 1):
                    cands.add(tok[i:i + L])
        for w in cands:
            if w in _COMMON or _BAD_TOKEN.search(w) or content_len(w) < 1 or any(b in w for b in self.banned):
                continue
            rec = self.words.get(w)
            if rec is None:
                rec = self.words[w] = [0.0, now, []]
            rec[0] = rec[0] * 0.5 ** ((now - rec[1]) / (3 * 86400)) + 1.0     # 3 天减半
            rec[1] = now
            if sender and sender not in rec[2]:
                rec[2] = (rec[2] + [sender])[-5:]
        if len(self.words) > self.MAX:
            for w in sorted(self.words, key=lambda x: self._score(x, now))[: len(self.words) - self.MAX]:
                del self.words[w]
        self.dirty = True

    def _score(self, w: str, now: float) -> float:
        n, last, who = self.words[w]
        return n * 0.5 ** ((now - last) / (3 * 86400)) * (1 + 0.5 * (len(who) - 1))

    def slang(self, n: int = 5, now: Optional[float] = None) -> List[str]:
        """够格的梗词：两个以上的人说过、加起来三遍以上；或者一个人说了五遍以上。两周没人说就不算了。"""
        now = now if now is not None else time.time()
        ok = []
        for w, (cnt, last, who) in self.words.items():
            live = cnt * 0.5 ** ((now - last) / (3 * 86400))
            if now - last > 14 * 86400:
                continue
            if (len(who) >= 2 and live >= 2.5) or live >= 4.5:
                ok.append(w)
        sc = {w: self._score(w, now) for w in ok}
        # 互相包含、次数差不多的只留最长的（「典中典」盖过「典中」「中典」）
        keep = [w for w in ok if not any(w != o and w in o and sc[o] >= sc[w] * 0.8 for o in ok)]
        keep.sort(key=lambda w: (-sc[w], -len(w)))
        out: List[str] = []
        for w in keep:
            if not any(w in o or o in w for o in out):
                out.append(w)
        return out[:n]

    def forget(self, w: str) -> bool:
        w = (w or "").strip().lower()
        hit = w in self.words
        self.words.pop(w, None)
        if w and w not in self.banned:
            self.banned = (self.banned + [w])[-100:]
        self.dirty = True
        return hit

    # ── 接梗管不管用
    def replied(self, mode: str, now: Optional[float] = None) -> None:
        self.last = (mode, now if now is not None else time.time())
        self.dirty = True

    def react(self, text: str, now: Optional[float] = None) -> str:
        """她上一句之后 10 分钟内的第一句话：笑了算好，「？」「没懂」「好冷」算冷。返回 好 / 冷 / ""。"""
        now = now if now is not None else time.time()
        mode, ts = self.last
        if not mode or now - ts > 600:
            return ""
        self.last = ("", 0.0)
        t = (text or "").strip()
        r = "冷" if _CONFUSED.search(t) else "好" if _LAUGHED.search(t) else ""
        if r:
            rec = self.fb.setdefault(mode, [0.0, 0.0])
            for i in (0, 1):
                rec[i] *= 0.9                                                    # 越早的越不算数
            rec[0 if r == "好" else 1] += 1.0
            self.dirty = True
        return r

    def mood_hint(self, mode: str) -> str:
        """这个会话对这种接法反应怎么样（攒够了才说）。"""
        good, cold = self.fb.get(mode, [0.0, 0.0])
        if good + cold < 3:
            return ""
        if cold >= good * 1.5 + 1:
            return "（这里对我这样接反应一般，少玩梗、好好说话。）"
        if good >= cold * 2 + 2:
            return "（这里挺吃我这样接的。）"
        return ""

    # ── 存取
    def dump(self) -> str:
        self.dirty = False
        return json.dumps({"w": self.words, "b": self.banned, "f": self.fb}, ensure_ascii=False)

    @classmethod
    def load(cls, raw: str) -> "SessionStyle":
        s = cls()
        try:
            d = json.loads(raw or "{}")
            s.words = {str(k): [float(v[0]), float(v[1]), [str(x) for x in v[2]][-5:]]
                       for k, v in (d.get("w") or {}).items() if isinstance(v, list) and len(v) == 3}
            s.banned = [str(x) for x in (d.get("b") or [])][-100:]
            s.fb = {str(k): [float(v[0]), float(v[1])] for k, v in (d.get("f") or {}).items()
                    if isinstance(v, list) and len(v) == 2}
        except (ValueError, TypeError):
            pass
        return s


# ══════════════════════════════════════════════ v5.7 不复读
# 陪伴 bot 最常见的出戏：每句都「哈哈」开头、三句里两句「抱抱你」、末尾总挂同一个「呢~」。
# 只看她自己最近几句（这段对话里），找出反复出现的开头 / 短语 / 结尾，提醒她这次换个说法。不调模型。
_CORE = re.compile(r"[\s，,。.！!？?、；;：:…~～\"'“”‘’（）()\[\]【】《》<>*_\-—]+")
_EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]")


def _core(s: str) -> str:
    return _CORE.sub("", _EMOJI.sub("", s or ""))


def _opener(s: str) -> str:
    t = _EMOJI.sub("", (s or "").strip())
    m = re.match(r"^[（(][^）)]{1,12}[）)]", t)          # （探头）这种动作开头算一个整体
    if m:
        return m.group(0)
    c = re.sub(r"(.)\1{2,}", r"\1\1", _core(t))      # 哈哈哈哈 → 哈哈
    return c[:2]


def _phrases(replies: List[str], min_reply: int, n_lo: int = 3, n_hi: int = 6) -> List[str]:
    """在 min_reply 句以上里都出现过的短语（3～6 字，挑最长的，不互相包含）。"""
    cnt: Dict[str, int] = {}
    for r in replies:
        c = _core(r)
        seen = set()
        for n in range(n_lo, n_hi + 1):
            for i in range(0, max(0, len(c) - n + 1)):
                g = c[i:i + n]
                if g not in seen:
                    seen.add(g)
        for g in seen:
            cnt[g] = cnt.get(g, 0) + 1
    cands = [g for g, k in cnt.items() if k >= min_reply and not re.fullmatch(r"[\da-zA-Z]+", g)
             and not all(ch in "的了吗呢吧啊呀哦嗯我你他她它是在有也就都" for ch in g)]
    cands.sort(key=lambda g: (-len(g), -cnt[g]))
    out: List[str] = []
    for g in cands:
        if any(g in x for x in out):
            continue
        out.append(g)
        if len(out) >= 2:
            break
    return out


def repeat_hint(replies: List[str], keep: Optional[List[str]] = None, similar=None) -> str:
    """她最近几句（旧 → 新）里反复用的说法。没有返回空串。

    keep：她本来就该常说的（style.md 的口头禅、群里的梗词），不算复读。
    similar(a, b)：可选的相似度函数，最近两句几乎一样时单独提醒。"""
    rs = [r.strip() for r in replies if r and r.strip() and not is_silence(r)][-6:]
    if len(rs) < 3:
        return ""
    keep = [k for k in (keep or []) if k]

    def kept(x: str) -> bool:
        return any(x in k or k in x for k in keep)

    notes: List[str] = []
    ops = [_opener(r) for r in rs[-5:]]
    top = max(set(ops), key=ops.count) if ops else ""
    ph = [g for g in _phrases(rs, 3) if not kept(g)]
    if top and ops.count(top) >= 3 and not kept(top):
        if any(g.startswith(top) for g in ph):      # 「我也想你了」比「我也」开头更说得清
            ph = [g for g in ph if g.startswith(top)][:1] + [g for g in ph if top not in g][:1]
        else:
            ph = [g for g in ph if top not in g]
            notes.append(f"老是用「{top}」开头")
    if ph:
        notes.append("总说" + "、".join(f"「{g}」" for g in ph))
    ends = [r.rstrip()[-2:] for r in rs[-5:] if len(r.strip()) >= 4]
    if len(ends) >= 4:
        e = max(set(ends), key=ends.count)
        if (ends.count(e) >= 4 and not kept(e) and not any(e in g for g in ph)
                and re.search(r"[~～♪♡❤^>＜<w]|[\U0001F300-\U0001FAFF]|[呢啦呀哦嘛哟喵]", e)):
            notes.append(f"句尾总是「{e}」")
    if similar is not None and len(rs) >= 2:
        try:
            if similar(rs[-1], rs[-2]) >= 0.8:
                notes.append("刚才两句几乎一样")
        except Exception:
            pass
    if not notes:
        return ""
    return "（我最近几句" + "，".join(notes) + "。这次换个说法，意思和语气不用变，也别刻意解释。）"


def phrase_list(sections: Dict[str, str]) -> List[str]:
    """style.md「口头禅」那段里的词（她本来就该常说的，不算复读）。"""
    raw = sections.get("phrases", "")
    words = [w.strip(" -*•、，,。「」\"'") for w in re.split(r"[\n、，,；;/]", raw)]
    return [w for w in words if 1 <= len(w) <= 20]
