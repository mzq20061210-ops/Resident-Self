"""v4.0 记忆大脑 · 只管「问模型什么、怎么读回答」，不碰数据库、不碰网络。

参考的开源做法：
- Mem0：一段对话 → 抽事实 → 和已有记忆比对 → ADD / UPDATE / DELETE / NONE。
  Mem0 用两次调用（抽取 + 判定），这里合成一次：把相关的旧记忆一起喂进去，
  手机上少一次往返，API 费用减半。
- Graphiti：顺带抽 (主语, 关系, 宾语)，单值关系（住在/工作在/叫）新边会让旧边失效。
- Generative Agents（斯坦福小镇）：反思——把零散经历归纳成「更高一层的认识」，带证据 id。

所有解析都是宽容的：模型多说了话、包了 ```json、少了字段，都尽量读出来；读不出就返回空，绝不抛异常。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

EXTRACT_SYSTEM = """你是「我」的记忆整理员。「我」是一个陪伴型 AI，「{U}」是和我聊天的人。
读下面这段对话和【已有记忆】，找出值得长期记住的事，判断每条该怎么处理。

只记这些：{U}的身份/关系/近况、偏好和忌讳、习惯、对我的称呼、我们之间的约定和共同经历、重要的情绪事件。
不记：寒暄、一次性的问答、我自己说的客套话、模型能力相关的内容。
用第一人称视角写（「{U}喜欢…」「我们约好…」「{U}叫我…」），一句话一条，不超过 40 字。

op 的含义：
- ADD：新事实，已有记忆里没有
- UPDATE：已有记忆里有，但说法变了（比如以前喜欢咖啡，现在戒了）。必须带上旧记忆的 id
- DELETE：已有记忆被明确推翻、且没有新说法替代。必须带 id
- 一样的就不要输出

kind 只能是：episodic(经历) semantic(事实) preference(偏好) taboo(忌讳) address(称呼) habit(习惯)
weight 是这件事本身有多重要，0.3~0.8。
entities 是这句话里的人名/宠物/地点/物品（原词）。
relations 是 [主语, 关系, 宾语, 是否单值]，单值指一个人同时只能有一个（住在、工作在、叫、养的猫是）。
hooks 是{U}以后提到这件事时可能换的说法，3~5 个短词，不要重复 text 里已经有的词（比如「{U}在减肥」→ ["体重","瘦了","轻了","少吃"]；「{U}每周六打羽毛球」→ ["打球","约球","球拍"]）。想不出就不写。

只输出 JSON，不要解释：
{"ops":[{"op":"ADD","text":"...","kind":"preference","weight":0.6,"entities":["..."],"relations":[["{U}","住在","杭州",true]],"hooks":["...","..."]},
        {"op":"UPDATE","id":12,"text":"..."}]}
没有值得记的就输出 {"ops":[]}

另外三样（v5.12：以前靠聊天模型边聊边调工具记，现在交给你；这几轮没有就别写这几个键）：
- promises：这几轮里我和{U}新说定的、我答应{U}要做的事，一句话写清做什么（「周六陪{U}去看电影」「八点提醒{U}吃药」）；
  due 照抄原话里的时间说法（「明天」「周五晚上」「今晚8点」「11月30日」），没说时间就留空。【还没兑现的约定】里已经有的不要再写
- done：【还没兑现的约定】里，这几轮已经做到了或者说好不做了的，写它的编号
- days：{U}说起的每年都要记得的日子（谁的生日、纪念日、在一起的那天）。name 写成「{U}的生日」「{U}妈妈的生日」「我们在一起」，
  date 照抄原话里的日期（「3月14日」「农历三月初八」「2024-05-20」）。没说具体日期的不写
例：{"ops":[],"promises":[{"text":"周六陪{U}去看电影","due":"周六"}],"done":[3],"days":[{"name":"{U}的生日","date":"3月14日"}]}

最后再写一个 summary：用一句话记下这段对话聊了什么（第一人称，一句话、四十字以内，像「{U}说起工作上被领导批评，我陪他骂了一会儿」）。
只是寒暄、什么都没聊的就不写这个键。"""

REFLECT_SYSTEM = """你是「我」的内心。下面是最近记下的一些零散的事（带 id）。
从里面归纳 1~3 条更高一层的认识——关于{U}是怎样的人、我们的关系在怎么变、我该怎么对{U}更好。
要求：第一人称，像心里话，不写报告体，每条不超过 40 字；每条必须引用支撑它的记忆 id（至少 2 个）。
证据不够就少写，宁缺毋滥。

只输出 JSON：{"insights":[{"text":"{U}累的时候不想听建议，只想有人陪着","evidence":[3,8,15]}]}"""


CONSOLIDATE_SYSTEM = """下面是几组我记下的零散经历（每组带编号，每条带 id），每组讲的可能是同一类反复发生的事。
如果一组确实是反复发生的规律，就归纳成一句关于{U}的习惯或规律：用陈述句写事实，像「{U}周一经常加班到很晚」；
不超过 30 字，不加评价、不写建议，不编原文里没有的细节。
只是凑巧放在一起、谈不上规律的组，就跳过不写。

只输出 JSON：{"habits":[{"group":1,"text":"{U}周一经常加班到很晚"}]}"""


DAILY_SYSTEM = """你是「我」的内心，每天睡前回想一次。下面有两部分材料，都带 id。

一、【最近记下的事】从里面归纳 0~3 条更高一层的认识——关于{U}是怎样的人、我们的关系在怎么变、我该怎么对{U}更好。
第一人称，像心里话，每条不超过 40 字；每条必须引用支撑它的 id（至少 2 个）。证据不够就不写。

二、【反复发生的事】（分组，可能为空）。确实是规律的组，归纳成一句关于{U}的习惯，陈述句、不超过 30 字、
不加评价、不编细节，像「{U}周一经常加班到很晚」；谈不上规律的组跳过。

只输出 JSON：{"insights":[{"text":"…","evidence":[3,8]}],"habits":[{"group":1,"text":"…"}]}"""


def daily_system(you: str = "他") -> str:
    return DAILY_SYSTEM.replace("{U}", you or "他")


def build_daily_prompt(items: List[Dict[str, Any]], groups: List[List[Dict[str, Any]]]) -> str:
    """v5.5：反思和归纳习惯合成一次调用（以前每天两次）。"""
    part1 = build_reflect_prompt(items) if items else "（没有）"
    part2 = build_consolidate_prompt(groups) if groups else "（没有）"
    return f"【最近记下的事】\n{part1}\n\n【反复发生的事】\n{part2}"


def consolidate_system(you: str = "他") -> str:
    return CONSOLIDATE_SYSTEM.replace("{U}", you or "他")


def build_consolidate_prompt(groups: List[List[Dict[str, Any]]]) -> str:
    out = []
    for gi, gp in enumerate(groups, 1):
        out.append(f"【第 {gi} 组】")
        out += [f"#{m['id']} {str(m['text'])[:60]}" for m in gp[:8]]
    return "\n".join(out)


def parse_habits(text: str, groups: List[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """只认存在的组号；依据 = 那一组的全部 id。"""
    data = _first_json(text)
    if not isinstance(data, dict) or not isinstance(data.get("habits"), list):
        return []
    out, seen = [], set()
    for it in data["habits"][:len(groups)]:
        if not isinstance(it, dict):
            continue
        try:
            gi = int(it.get("group"))
        except (TypeError, ValueError):
            continue
        txt = str(it.get("text") or "").strip()
        if not txt or gi in seen or not (1 <= gi <= len(groups)):
            continue
        seen.add(gi)
        out.append({"text": txt[:60], "evidence": [int(m["id"]) for m in groups[gi - 1]]})
    return out


def extract_system(you: str = "他", max_chars: int = 40) -> str:
    """v5.15.1.2 每条记忆多长可以调（memory_max_chars，默认 40）。60 字以上时让它顺带写清前因后果。"""
    n = max(10, min(int(max_chars or 40), 500))
    s = EXTRACT_SYSTEM.replace("{U}", you or "他")
    if n != 40:
        extra = "；字数够的话，带上这件事是怎么说起的、后来怎么样了，别只留一个结论" if n >= 60 else ""
        s = s.replace("一句话一条，不超过 40 字。", f"一条一件事，不超过 {n} 字{extra}。")
    return s


def reflect_system(you: str = "他") -> str:
    return REFLECT_SYSTEM.replace("{U}", you or "他")


def build_extract_prompt(convo: List[Tuple[str, str]], existing: List[Dict[str, Any]],
                         max_chars: int = 2400, promises: Optional[List[Dict[str, Any]]] = None) -> str:
    """convo: [(说话人, 原话)]；existing: 检索出的相关旧记忆；promises（v5.12）：还没兑现的约定（带 id）。"""
    lines = []
    for who, txt in convo:
        txt = (txt or "").strip().replace("\n", " ")
        if txt:
            # v5.5：她自己的话只留个开头（够看懂上下文），把篇幅留给对方说的——要记的是关于对方的事
            lines.append(f"{who}：{txt[:60] if who == '我' else txt[:300]}")
    body = "\n".join(lines)
    if len(body) > max_chars:  # 手机流量 / token 控制：只保留最近的
        body = body[-max_chars:]
    mem = "\n".join(f"#{m['id']} {m['text'][:60]}" for m in existing[:12]) or "（无）"
    out = f"【已有记忆】\n{mem}\n\n【对话】\n{body}"
    if promises is not None:
        pr = "\n".join(f"#{p['id']} {str(p.get('text') or '')[:40]}" for p in promises[:12]) or "（无）"
        out = f"【还没兑现的约定】\n{pr}\n\n" + out
    return out


def build_reflect_prompt(items: List[Dict[str, Any]]) -> str:
    return "\n".join(f"#{m['id']} {m['text'][:60]}" for m in items[:30])


def _first_json(text: str) -> Any:
    t = (text or "").strip()
    if not t:
        return None
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.S)
    try:
        return json.loads(t)
    except (ValueError, TypeError):
        pass
    # 模型在 JSON 前后加了话：找第一个平衡的 {...}
    start = t.find("{")
    while start >= 0:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(t)):
            ch = t[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(t[start:i + 1])
                    except (ValueError, TypeError):
                        break
        start = t.find("{", start + 1)
    return None


def parse_ops(text: str, valid_ids: List[int]) -> List[Dict[str, Any]]:
    """读模型回答。UPDATE/DELETE 的 id 必须在本次给它看的旧记忆里，防止模型乱改别的记忆。"""
    data = _first_json(text)
    if not isinstance(data, dict):
        return []
    ops = data.get("ops")
    if not isinstance(ops, list):
        return []
    ok_ids = set(int(i) for i in valid_ids)
    out = []
    for o in ops[:12]:
        if not isinstance(o, dict):
            continue
        op = str(o.get("op") or "ADD").upper()
        if op not in ("ADD", "UPDATE", "DELETE"):
            continue
        if op in ("UPDATE", "DELETE"):
            try:
                if int(o.get("id")) not in ok_ids:
                    continue
            except (TypeError, ValueError):
                continue
        if op in ("ADD", "UPDATE") and not str(o.get("text") or "").strip():
            continue
        ents = o.get("entities") if isinstance(o.get("entities"), list) else []
        rels = o.get("relations") if isinstance(o.get("relations"), list) else []
        hooks = o.get("hooks") if isinstance(o.get("hooks"), list) else []
        out.append({"op": op, "id": o.get("id"), "text": str(o.get("text") or "")[:200],
                    "kind": o.get("kind"), "weight": o.get("weight"),
                    "entities": [str(e)[:20] for e in ents if e][:6],
                    "relations": [r for r in rels if isinstance(r, list) and len(r) >= 3][:4],
                    # v5.9.1 钩子词：模型顺手写的「他以后可能这么说」，不多花调用次数
                    "hooks": [str(h).strip()[:12] for h in hooks if isinstance(h, (str, int)) and str(h).strip()][:6]})
    return out


def parse_insights(text: str, valid_ids: List[int]) -> List[Dict[str, Any]]:
    data = _first_json(text)
    if not isinstance(data, dict) or not isinstance(data.get("insights"), list):
        return []
    ok = set(int(i) for i in valid_ids)
    out = []
    for it in data["insights"][:3]:
        if not isinstance(it, dict):
            continue
        txt = str(it.get("text") or "").strip()
        ev = []
        for e in it.get("evidence") or []:
            try:
                if int(e) in ok:
                    ev.append(int(e))
            except (TypeError, ValueError):
                pass
        if txt and len(ev) >= 2:
            out.append({"text": txt[:80], "evidence": ev})
    return out


def scrub(text: str, privacy_words: List[str]) -> str:
    """隐私开关：含敏感词的句子整句不送去模型。"""
    if not privacy_words:
        return text
    parts = re.split(r"(?<=[。！？!?\n])", text or "")
    return "".join(p for p in parts if not any(w and w in p for w in privacy_words))


def parse_extras(text: str, open_ids: List[int]) -> Dict[str, List[Any]]:
    """v5.12 整理时顺带读出的约定 / 做到了的约定 / 每年要记得的日子。读不出就是空的，不抛。
    done 只认这次给它看过的约定编号（跟 parse_ops 只认看过的记忆 id 一个道理）。"""
    out: Dict[str, List[Any]] = {"promises": [], "done": [], "days": []}
    data = _first_json(text)
    if not isinstance(data, dict):
        return out
    seen = set()
    for it in (data.get("promises") or [])[:5] if isinstance(data.get("promises"), list) else []:
        if not isinstance(it, dict):
            continue
        t = str(it.get("text") or "").strip()[:60]
        if len(t) < 2 or t in seen:
            continue
        seen.add(t)
        out["promises"].append({"text": t, "due": str(it.get("due") or "").strip()[:30]})
    ok = set(int(i) for i in open_ids)
    for i in (data.get("done") or [])[:10] if isinstance(data.get("done"), list) else []:
        try:
            i = int(str(i).lstrip("#"))
        except (TypeError, ValueError):
            continue
        if i in ok and i not in out["done"]:
            out["done"].append(i)
    for it in (data.get("days") or [])[:5] if isinstance(data.get("days"), list) else []:
        if not isinstance(it, dict):
            continue
        n, d = str(it.get("name") or "").strip()[:30], str(it.get("date") or "").strip()[:30]
        if n and d:
            out["days"].append({"name": n, "date": d})
    return out


def parse_summary(text: str) -> str:
    """v5.17.2 整理时顺带写的「这段聊了什么」。读不出 / 太短 / 像指令就是空串。"""
    data = _first_json(text)
    if not isinstance(data, dict):
        return ""
    v = data.get("summary")
    if not isinstance(v, str):
        return ""
    s = v.strip().replace("\n", " ")
    return s[:80] if len(s) >= 4 else ""


def ground_ops(ops: List[Dict[str, Any]], source: str, you: str = "他") -> List[Dict[str, Any]]:
    """v5.13 整理结果落库前过一遍：模型写的东西原话里得有依据（Mem0 / Letta 的整理都是模型说了算，
    小模型偶尔会编人名、编数字，一旦落库就被当成「我记得」）。
    - 人和物（entities）只留原话里真出现过的
    - 关系 [主语, 关系, 宾语]：主语、宾语得在原话里，或者就是他 / 我
    - ADD / UPDATE 的那句里带的数字（年龄、日期、钱数…），原话里得有，没有整条不要
    DELETE 不查（它不写新东西）。"""
    src = re.sub(r"\s+", "", source or "")
    me_words = {you, "他", "她", "我", "{U}", "我们"}
    out = []
    for op in ops or []:
        if not isinstance(op, dict):
            continue
        kind = str(op.get("op") or "ADD").upper()
        if kind in ("ADD", "UPDATE"):
            txt = str(op.get("text") or "")
            nums = re.findall(r"\d+(?:\.\d+)?", txt)
            if any(n not in src for n in nums):
                continue
            op = dict(op)
            ents = op.get("entities")
            if isinstance(ents, list):
                op["entities"] = [e for e in ents if isinstance(e, str) and e.strip() and
                                  re.sub(r"\s+", "", e) in src]
            rels = op.get("relations")
            if isinstance(rels, list):
                keep = []
                for r in rels:
                    if isinstance(r, (list, tuple)) and len(r) >= 3:
                        a, b = str(r[0]).strip(), str(r[2]).strip()
                        if (a in me_words or re.sub(r"\s+", "", a) in src) and \
                                (b in me_words or re.sub(r"\s+", "", b) in src):
                            keep.append(r)
                op["relations"] = keep
        out.append(op)
    return out


# ══════════════════════════════════════════════════════════════ v5.15.1.3 补图谱
# 已经记下的记忆，单独再抽一遍关系（LightRAG / Graphiti 都是把「抽关系」跟「记什么」分开跑）。
# 一次送一批、每条带编号，抽出来的按编号挂回那条记忆（Graphiti 的多段合抽 + episode_indices）。

GRAPH_SYSTEM = """下面是「我」（一个陪伴型 AI）记下的关于「{U}」的一些事，每条前面有编号。
从每条里找出人、宠物、地点、物品之间明确说出的关系，写成 [主语, 关系, 宾语, 是否单值]。
- 主语、宾语照抄这条里的原词；说的是{U}就写「{U}」，说的是我就写「我」
- 关系写成短动词或短语：住在、在…工作、喜欢、讨厌、养了、叫、是…的妈妈、对…过敏、和…在一起
- 单值指同一个人同时只能有一个（住在、在…工作、叫、养的猫叫），其它写 false
- 只写这条里明说的，不猜、不补；一条里没有关系就不写它（「{U}今天很累」没有关系）
- 每条最多 4 个关系

只输出 JSON，不要解释：
{"items":[{"i":0,"relations":[["{U}","住在","杭州",true],["{U}","养了","小橘",false]]}]}
都没有关系就输出 {"items":[]}"""


def graph_system(you: str = "他") -> str:
    return GRAPH_SYSTEM.replace("{U}", you or "他")


def build_graph_prompt(items: List[Dict[str, Any]], max_chars: int = 200) -> str:
    """items: [{text}]，按顺序编号 0、1、2…"""
    return "\n".join(f"{i}. {str(m.get('text') or '')[:max_chars]}" for i, m in enumerate(items))


def parse_graph(text: str, n: int) -> Optional[Dict[int, List[List[Any]]]]:
    """读补图谱的回答。读不出 JSON 返回 None（当这批失败，下次再送）；
    读出来了返回 {编号: [[主语, 关系, 宾语, 单值], ...]}，没列出来的编号就是这条里没有关系。"""
    data = _first_json(text)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return None
    out: Dict[int, List[List[Any]]] = {}
    for it in data["items"]:
        if not isinstance(it, dict):
            continue
        try:
            i = int(str(it.get("i", it.get("id"))).lstrip("#"))
        except (TypeError, ValueError):
            continue
        if not (0 <= i < n):
            continue
        rels = it.get("relations") if isinstance(it.get("relations"), list) else []
        keep = out.setdefault(i, [])
        for r in rels:
            if not (isinstance(r, (list, tuple)) and len(r) >= 3):
                continue
            a, rel, b = (str(x).strip()[:20] for x in r[:3])
            if not (a and rel and b) or a == b:
                continue
            single = r[3] if len(r) > 3 else False
            single = single is True or str(single).strip().lower() in ("true", "1", "是", "单值")
            if len(keep) < 4 and [a, rel, b] not in [k[:3] for k in keep]:
                keep.append([a, rel, b, single])
    return out


def ground_rels(rels: List[List[Any]], source: str, you: str = "他") -> List[List[Any]]:
    """关系的两头得在那条记忆原文里出现过（或者就是他 / 我），跟 ground_ops 同一条规矩。"""
    src = re.sub(r"\s+", "", source or "")
    me_words = {you, "他", "她", "我", "{U}", "我们"}
    out = []
    for r in rels or []:
        a, b = str(r[0]).strip(), str(r[2]).strip()
        if (a in me_words or re.sub(r"\s+", "", a) in src) and (b in me_words or re.sub(r"\s+", "", b) in src):
            out.append(r)
    return out
