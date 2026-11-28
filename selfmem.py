"""v5.8.1 她自己说过的事（自述）：她随口说的「我喜欢草莓」「我怕打雷」「我小时候在海边长大」，记下来，以后别打架。

为什么要有：插件以前只记「他」的事。她自己的设定除了 self.md 写的，全是模型当场编的——
今天说喜欢草莓，下周说没吃过；跟 A 说怕打雷，跟 B 说最爱下雨天。角色扮演的研究里这是最常见的出戏：
模型常跟自己前面说过的话矛盾（Abdulhai 等，2025，arXiv 2511.00222），没有明确提示时也想不起自己的设定（arXiv 2603.19313）。

怎么做（纯规则，不调模型）：
- 只看她说出口的回复，只认「关于她自己、长期成立」的句子：喜好（喜欢 / 讨厌 / 怕 / 爱吃 / 不喝…）、
  习惯（每天 / 平时 / 从来不…）、过去（小时候 / 以前…）、身份（X 座、属 X、X 人、老家在 X、今年 N 岁）
- 不认：问句、假设（如果 / 要是）、此刻的状态（现在 / 今天 / 刚才 / 正在）、跟对方有关的（喜欢你、想你、陪你…）、像指令的
- 同一件事说第二遍：加一次「说过几次」；说了相反的（喜欢 → 不喜欢）：旧的作废，新的算数（人也会变）
- 聊到相关的（对方问「你怕什么」，或者说到她提过的东西）时，放进这一轮：「我自己说过的：我怕打雷」
存在 state 表里一份 JSON，最多 200 条。self.md 永远优先：这里只记 self.md 没写到的细节。
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

try:
    from .textutil import coverage, content_len, looks_like_instruction, safe_text, text_similarity
except ImportError:  # pragma: no cover
    from textutil import coverage, content_len, looks_like_instruction, safe_text, text_similarity  # type: ignore

MAX_FACTS = 200
KEY = "self_facts"

# 类：like 喜欢 / dislike 不喜欢 / fear 怕 / habit 习惯 / past 过去 / origin 从哪来 / ident 身份
_ADV = r"(?:其实|一直|从小|本来|也|还|就|最|超|超级|特别|真的|可|挺|蛮|很|比较|天生|向来|打小)*"
_LIKE = r"(?:喜欢|爱吃|爱喝|爱看|爱听|爱玩|最爱|超爱|偏爱|迷)"
_DISLIKE = r"(?:讨厌|不喜欢|不爱吃|不爱喝|不爱|不吃|不喝|受不了|烦)"
_FEAR = r"(?:怕|害怕|恐惧)"
_PATTERNS: List[Tuple[str, "re.Pattern"]] = [
    ("dislike", re.compile(r"我" + _ADV + r"(" + _DISLIKE + r")(.{1,16})")),
    ("like", re.compile(r"我" + _ADV + r"(" + _LIKE + r")(.{1,16})")),
    ("fear", re.compile(r"我" + _ADV + r"(" + _FEAR + r")(?!你|他|她)(.{1,12})")),
    ("past", re.compile(r"我(小时候|以前|之前上学的时候|上学的时候|读书的时候|从小)(.{3,20})")),
    ("origin", re.compile(r"我(老家在|老家是|是在)(.{2,10}?)(长大|出生|人)?(?=[，。！!~～…]|$)")),
    ("origin", re.compile(r"我是(.{2,6}?)人(?=[，。！!~～…啦呀哦呢]|$)")),
    ("ident", re.compile(r"我(?:是)?(白羊|金牛|双子|巨蟹|狮子|处女|天秤|天蝎|射手|摩羯|水瓶|双鱼)座")),
    ("ident", re.compile(r"我属(鼠|牛|虎|兔|龙|蛇|马|羊|猴|鸡|狗|猪)")),
    ("ident", re.compile(r"我(?:今年)?([一二两三四五六七八九十\d]{1,3})岁")),
    ("habit", re.compile(r"我" + r"(?:其实|也|一直)*" + r"(每天|平时|一般|经常|总是|从来不|从不|每次都|每周)(.{2,16})")),
]
# 不认的整句
_SKIP_SENT = re.compile(r"如果|要是|假如|假设|假装|万一|是不是|会不会|难道|才怪|骗你|开玩笑|逗你|你猜|"
                        r"现在|刚才|刚刚|今天|今晚|正在|这会儿|马上|待会|明天|昨天")
# 宾语里有这些就不是「关于她自己」（跟他有关 / 关系里的话，归心那边管）
_SKIP_OBJ = re.compile(r"你|他|她|我们|咱|人家|自己|主人|宝宝|宝贝|亲爱的|这样|那样|这个|那个|这种|一下|什么|怎么|多少|几")
_TRAIL = re.compile(r"[呢啦呀哦嘛哟吧啊哈嘿喔噢~～…\s]+$")
_QUESTION_END = re.compile(r"[？?]\s*$|[吗嘛么]\s*[。！!~～]*$")


def _sentences(text: str) -> List[str]:
    t = re.sub(r"[（(][^）)]{0,20}[）)]", "", text or "")       # 动作描写（探头）不算
    return [s.strip() for s in re.split(r"(?<=[。！!？?~～…\n])|[，,；;]", t) if s and s.strip()]


def _clean_obj(obj: str) -> str:
    o = re.split(r"[，,。！!？?；;~～…\n]", obj)[0]
    o = re.sub(r"^(的|了|着|过|是|吃|喝|看|听|玩)", lambda m: m.group(0) if m.group(0) in "吃喝看听玩" else "", o)
    o = _TRAIL.sub("", o).strip("「」\"'“”")
    o = re.sub(r"(了|的话|啦|呢|呀|哦|的)$", "", o)
    return o.strip()


def extract(text: str) -> List[Dict[str, Any]]:
    """她的一句回复 → 里面「关于她自己、长期成立」的说法：[{cat, verb, obj, text}]。"""
    out: List[Dict[str, Any]] = []
    if not text or looks_like_instruction(text):
        return out
    for s in _sentences(text):
        if len(s) < 3 or _QUESTION_END.search(s) or _SKIP_SENT.search(s):
            continue
        for cat, rx in _PATTERNS:
            m = rx.search(s)
            if not m:
                continue
            if cat == "ident":
                obj = m.group(0)[1:].replace("今年", "")
                verb = ""
            elif cat == "origin" and m.re.pattern.startswith("我是"):
                verb, obj = "是", m.group(1) + "人"
            else:
                verb, obj = m.group(1), _clean_obj(m.group(2))
                if cat == "origin":
                    obj = _clean_obj(m.group(2)) + (m.group(3) or "")
            if not obj or _SKIP_OBJ.search(obj) or (cat not in ("ident",) and content_len(obj) < 1):
                continue
            if cat in ("like", "dislike", "fear") and len(obj) > 12:
                continue
            body = (verb + obj) if cat not in ("ident",) else obj
            sent = "我" + body
            if cat == "habit" and not re.search(r"[\u4e00-\u9fff]{2}", obj):
                continue
            out.append({"cat": cat, "verb": verb, "obj": obj, "text": safe_text(sent)[:30]})
            break                                    # 一句只认一个说法
    return out


def _obj_key(obj: str) -> str:
    return re.sub(r"^(吃|喝|看|听|玩)", "", obj)


def _sub(f: Dict[str, Any]) -> str:
    """只能有一个值的那几类（老家、星座、属相、年龄）：同一类说了别的 = 改口。返回子类，不是这几类返回空串。"""
    if f["cat"] == "origin":
        return "origin"
    if f["cat"] == "ident":
        o = f["obj"]
        return "座" if o.endswith("座") else "属" if o.startswith("属") else "岁" if o.endswith("岁") else ""
    return ""


def _mentions(q: str, obj: str) -> bool:
    k = _obj_key(obj)
    if len(k) < 2 or content_len(k) < 2:
        return False
    return k in q or coverage(k, q) >= 0.75


def _same_thing(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    ka, kb = _obj_key(a["obj"]), _obj_key(b["obj"])
    return ka == kb or (min(len(ka), len(kb)) >= 2 and (ka in kb or kb in ka)) or text_similarity(ka, kb) >= 0.6


_OPPOSITE = {("like", "dislike"), ("dislike", "like")}


class SelfFacts:
    def __init__(self, raw: str = ""):
        try:
            d = json.loads(raw or "{}")
        except (ValueError, TypeError):
            d = {}
        d = d if isinstance(d, dict) else {}
        self.items: List[Dict[str, Any]] = [x for x in d.get("items") or [] if isinstance(x, dict) and x.get("text")]
        self.next = int(d.get("next") or (max([int(x.get("id") or 0) for x in self.items] or [0]) + 1))
        self.dirty = False

    def dump(self) -> str:
        self.dirty = False
        return json.dumps({"next": self.next, "items": self.items}, ensure_ascii=False)

    def active(self) -> List[Dict[str, Any]]:
        return [x for x in self.items if not x.get("gone")]

    def observe(self, reply: str, now: Optional[float] = None, persona: str = "") -> List[Tuple[str, Dict[str, Any]]]:
        """她说了一句。返回做了什么 [("新", 条目) / ("又说", 条目) / ("改口", 新条目)]。
        persona：self.md 的正文——里面已经写了的东西不重复记。"""
        now = now if now is not None else time.time()
        done: List[Tuple[str, Dict[str, Any]]] = []
        for f in extract(reply):
            if persona and _obj_key(f["obj"]) and _obj_key(f["obj"]) in persona and f["cat"] != "habit":
                continue
            sub = _sub(f)
            same = next((x for x in self.active() if x["cat"] == f["cat"] and _same_thing(x, f)
                         and (not sub or _sub(x) == sub)), None)
            if same is not None:
                same["n"] = int(same.get("n") or 1) + 1
                same["last"] = now
                done.append(("又说", same))
                self.dirty = True
                continue
            flip = next((x for x in self.active() if ((x["cat"], f["cat"]) in _OPPOSITE and _same_thing(x, f))
                         or (sub and _sub(x) == sub)), None)
            e = dict(f, id=self.next, n=1, first=now, last=now)
            self.next += 1
            if flip is not None:
                flip["gone"] = now
                flip["by"] = e["id"]
                e["was"] = flip["text"]
                done.append(("改口", e))
            else:
                done.append(("新", e))
            self.items.append(e)
            self.dirty = True
        if len(self.items) > MAX_FACTS:                # 先扔作废的，再扔只说过一次、最久没提的
            self.items.sort(key=lambda x: (not x.get("gone"), int(x.get("n") or 1) > 1, float(x.get("last") or 0)))
            self.items = self.items[len(self.items) - MAX_FACTS:]
            self.items.sort(key=lambda x: int(x.get("id") or 0))
        return done

    def remove(self, i: int) -> bool:
        n = len(self.items)
        self.items = [x for x in self.items if int(x.get("id") or 0) != int(i)]
        self.dirty = self.dirty or len(self.items) != n
        return len(self.items) != n

    # ---- 这一轮放哪几条
    _ASK = [("like", re.compile(r"你.{0,4}(喜欢|爱吃|爱喝|爱看|爱听|最爱|口味|偏好|讨厌|不喜欢|不吃|不爱)")),
            ("fear", re.compile(r"你.{0,4}(怕|害怕|恐惧)")),
            ("past", re.compile(r"你(小时候|以前|上学|读书|童年)")),
            ("origin", re.compile(r"你.{0,3}(老家|哪里人|哪儿人|在哪长大|在哪出生|是哪的)")),
            ("座", re.compile(r"你.{0,3}星座")),
            ("属", re.compile(r"你.{0,3}(属什么|属啥|生肖|属相)")),
            ("岁", re.compile(r"你.{0,3}(几岁|多大|年纪|年龄)")),
            ("habit", re.compile(r"你.{0,3}(平时|每天|一般|习惯|周末都)"))]

    def relevant(self, query: str, limit: int = 3) -> List[Dict[str, Any]]:
        """这句话跟她说过的哪几条有关：问到她这一类（「你喜欢吃什么」），或者提到了她说过的东西（「我买了榴莲」）。"""
        q = (query or "").strip()
        if not q:
            return []
        act = self.active()
        if not act:
            return []
        asked = {cat for cat, rx in self._ASK if rx.search(q)}
        if "like" in asked:
            asked.add("dislike")
        scored = []
        for x in act:
            s = 0.0
            cov = coverage(q, x["obj"]) if content_len(x["obj"]) >= 1 else 0.0
            if _mentions(q, x["obj"]):
                s = 2.0                                       # 提到了她说过的那个东西
            elif x["cat"] in asked or (x["cat"] == "ident" and _sub(x) in asked):
                s = 1.0 + 0.5 * cov + (0.2 if x["cat"] == "like" else 0.0)
            if s:
                scored.append((s + min(int(x.get("n") or 1), 5) * 0.05 + float(x.get("last") or 0) * 1e-12, x))
        scored.sort(key=lambda r: -r[0])
        return [x for _, x in scored[:limit]]
