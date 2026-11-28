"""她怎么说出口：分段回复（拆成几条、按心情停顿）和主动找人（找谁、为什么、怎么问模型）。

v5.5 由这些文件合成（按顺序）：reply.py、proactive.py
"""

from __future__ import annotations

import json
import random
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from typing import List, Optional

try:
    from .common import (_strip_cmd, logger)
    from .textutil import (looks_like_instruction, safe_text)
    from .persona import guilt_hook
except ImportError:  # pragma: no cover
    from common import (_strip_cmd, logger)  # type: ignore
    from persona import guilt_hook  # type: ignore
    from textutil import (looks_like_instruction, safe_text)  # type: ignore


# ══════════════════════════════════════════════════════════════ 分段回复：把她一大段话拆成几条，像真人打字一样一条一条发。（v5.4 及以前是 reply.py）
#
# 只是纯函数（怎么拆、每条之间停多久），发送在 main.py 的 on_decorating_result 钩子里。
#
# 和 AstrBot 自带的「分段回复」（平台设置 → segmented_reply）的区别：
# - 不拆不该拆的：代码、列表、链接、太长的说明，整段发
# - 不拆引号和括号里面的话（「你说"好呀"然后呢」不会从中间断开）
# - 太短的碎片并到旁边，不会单独发一个「嗯。」
# - 停顿跟着她的心情走：激动时打字快、一条接一条；低落、困的时候慢一点
# 两个只开一个。插件检测到 AstrBot 自带的开着，就自动让给它。

ENDERS = set("。！？!?~～…")
OPEN = {"「": "」", "『": "』", "“": "”", "（": "）", "(": ")", "《": "》", "【": "】", '"': '"'}
FORMATTED = re.compile(r"```|^\s*(?:[-*•]|\d+[.、)])\s+\S|https?://|^\s*#{1,6}\s|\|.*\|", re.M)


def _sentences(line: str) -> List[str]:
    """在句末标点后断开；引号、括号里面不断；连着的标点（「？！」「……」）跟前一句走。"""
    out, cur, stack = [], "", []
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        cur += ch
        if stack and ch == stack[-1]:
            stack.pop()
        elif ch in OPEN and not (ch == '"' and stack and stack[-1] == '"'):
            stack.append(OPEN[ch])
        elif ch in ENDERS and not stack:
            while i + 1 < n and (line[i + 1] in ENDERS or line[i + 1] in "」』”）)》】\""):
                i += 1
                cur += line[i]
            out.append(cur)
            cur = ""
        i += 1
    if cur.strip():
        out.append(cur)
    return [s.strip() for s in out if s.strip()]


def _core_len(s: str) -> int:
    return len(re.sub(r"[。！？!?~～…，,、\s]", "", s))


def _join(a: str, b: str, newline: bool) -> str:
    """并两条。原来在两行的，中间留个换行；同一行里的直接接上。"""
    if newline:
        return a.rstrip() + "\n" + b.lstrip()
    return a + b


def split_reply(text: str, max_segments: int = 4, min_len: int = 2, max_total: int = 220,
                strip_period: bool = True) -> List[str]:
    """拆成几条。不该拆（太长、有格式）就原样返回一条。"""
    t = (text or "").strip()
    if not t:
        return []
    if len(t) > max_total or FORMATTED.search(t):
        return [t]
    pieces: List[List] = []           # [文本, 是否新起一行]
    for line in t.split("\n"):
        line = line.strip()
        if not line:
            continue
        for k, s in enumerate(_sentences(line)):
            pieces.append([s, k == 0 and bool(pieces)])
    if len(pieces) <= 1:
        return [_tidy(t, strip_period)]
    # 太短的碎片（「嗯。」「好。」）并到前一条；第一条太短就并到后一条
    merged: List[List] = []
    for s, nl in pieces:
        if merged and _core_len(s) < min_len:
            merged[-1][0] = _join(merged[-1][0], s, nl)
        else:
            merged.append([s, nl])
    if len(merged) > 1 and _core_len(merged[0][0]) < min_len:
        merged[1][0] = _join(merged[0][0], merged[1][0], merged[1][1])
        merged[1][1] = merged[0][1]
        merged.pop(0)
    # 太多条：每次把相邻两条加起来最短的合并
    max_segments = max(1, int(max_segments))
    while len(merged) > max_segments:
        i = min(range(len(merged) - 1), key=lambda k: len(merged[k][0]) + len(merged[k + 1][0]))
        merged[i:i + 2] = [[_join(merged[i][0], merged[i + 1][0], merged[i + 1][1]), merged[i][1]]]
    return [_tidy(s, strip_period) for s, _ in merged if s.strip()]


def _tidy(s: str, strip_period: bool) -> str:
    s = s.strip()
    if strip_period and s.endswith("。") and not s.endswith("……"):
        s = s[:-1]
    return s


def typing_delay(next_seg: str, arousal: Optional[float] = None, valence: Optional[float] = None,
                 speed: float = 1.0, jitter: bool = True) -> float:
    """发下一条之前停多久（秒）。像在打字：字越多停越久；激动快一点，低落慢一点。"""
    if speed <= 0:
        return 0.0
    n = len(re.sub(r"\s", "", next_seg or ""))
    d = min(3.5, 0.5 + 0.09 * n)
    a = 0.4 if arousal is None else max(0.0, min(1.0, float(arousal)))
    f = 1.25 - 0.6 * a                       # 激动 0.65 倍 … 平静 1.25 倍
    if valence is not None and valence < -0.3:
        f *= 1.2                             # 难过的时候慢一点
    if jitter:
        f *= random.uniform(0.85, 1.15)
    return round(max(0.2, d * f) / speed, 2)


# ══════════════════════════════════════════════════════════════ 主动找他：她自己先开口。（v5.4 及以前是 proactive.py）
#
# 只在这三种时候，而且每种都有门槛：
#   约定   你们约好的事快到了（2 小时内）或刚过（12 小时内），他有 1 小时以上没说话
#   惦记   他之前说过让她心疼 / 不安的事（6~36 小时前），之后 6 小时以上没再说话 → 问问他现在怎么样
#   想他   他好几个小时没来（默认 4 小时），她心里的「想他」涨上来了，或者已经一整天没说话
#
# 无论哪种，都要同时满足：
# - 设置里开了（proactive_enabled），而且是完整档（要调聊天模型写这句话）
# - 在允许的时段里（默认 9~22 点），不在深夜，他没说「/安静」
# - 她上一条主动消息他已经回了——绝不连发
# - 这个会话今天还没到上限（默认 2 条），离她上次主动找他至少 3 小时
# - 他 7 天内说过话（很久没来的人不去打扰）
# - 他没发过「/主动 关」
#
# 这里只有纯函数（挑谁、为什么、怎么问模型、怎么清理模型的回答），发送在 main.py。

SCOPES = ("只找主人", "所有私聊", "私聊和群")
MIN_GAP_BETWEEN = 3 * 3600          # 两次主动之间至少隔多久
BYE_QUIET = 8 * 3600                # v5.13 他说了晚安 / 先忙之后，多久之内不因为「想他」「惦记」去找他（危机除外）
IDLE_DAYS = 7                       # 多少天没说话的人不再主动找


def parse_hours(spec: str) -> Tuple[int, int]:
    """「9-22」→ (9, 22)；「20-2」跨午夜也行。读不懂就用 9-22。"""
    m = re.match(r"\s*(\d{1,2})\s*[-~～到]\s*(\d{1,2})\s*$", str(spec or ""))
    if not m:
        return 9, 22
    a, b_raw = int(m.group(1)) % 24, int(m.group(2))
    b = 24 if b_raw == 24 else b_raw % 24       # v5.1：「0-24」是全天，以前被当成读不懂、退回 9-22
    return (a, b) if a != b else (9, 22)


def in_hours(now: float, hours: Tuple[int, int]) -> bool:
    h = time.localtime(now).tm_hour
    a, b = hours
    return a <= h < b if a < b else (h >= a or h < b)


def _human_gap(sec: float) -> str:
    if sec < 3600:
        return f"{max(1, int(sec // 60))} 分钟"
    if sec < 86400:
        return f"{int(sec // 3600)} 个小时"
    return f"{int(sec // 86400)} 天"


# ─────────────────────────────── 会话登记
class Registry:
    """每段对话一条：怎么找到它（umo）、谁、上次谁说的话、她主动过几次。存在 state 表里。"""

    KEY = "proactive_sessions"
    MAX = 500

    def __init__(self, raw: str = ""):
        try:
            d = json.loads(raw or "{}")
            self.s: Dict[str, Dict[str, Any]] = d if isinstance(d, dict) else {}
        except (ValueError, TypeError):
            self.s = {}

    def dump(self) -> str:
        if len(self.s) > self.MAX:
            keep = sorted(self.s.items(), key=lambda kv: kv[1].get("last_user", 0))[-self.MAX:]
            self.s = dict(keep)
        return json.dumps(self.s, ensure_ascii=False)

    def seen(self, session: str, umo: str, sender: str, group: str, hk: str, owner: str,
             now: float) -> Optional[str]:
        """他说话了。返回她上一条还没被回的主动消息（下一轮告诉她「是我先找他的」），没有返回 None。"""
        if not session:
            return None
        e = self.s.setdefault(session, {})
        pending = e.get("last_text") if e.get("unanswered") else None
        e.update({"umo": umo or e.get("umo") or session, "sender": sender, "group": group or "",
                  "hk": hk, "owner": owner, "last_user": now, "unanswered": 0})
        return pending

    def sent(self, session: str, text: str, reason: str, ref: str, now: float) -> None:
        e = self.s.setdefault(session, {})
        day = time.strftime("%Y%m%d", time.localtime(now))
        if e.get("day") != day:
            e["day"], e["count"] = day, 0
        e["count"] = int(e.get("count") or 0) + 1
        e.update({"last_bot": now, "last_text": text[:80], "last_reason": reason, "unanswered": 1})
        if reason == "missing":
            e["miss_day"] = day
        if ref:
            done = list(e.get("done") or [])
            done.append(ref)
            e["done"] = done[-30:]

    def mark_done(self, session: str, refs: List[str]) -> bool:
        """v5.7：这些事她已经在聊天里提过了（比如今天的生日），主动找人时不再为它开口。返回有没有新标的。"""
        if not session or not refs:
            return False
        e = self.s.setdefault(session, {})
        done = list(e.get("done") or [])
        new = [r for r in refs if r not in done]
        if not new:
            return False
        e["done"] = (done + new)[-30:]
        return True

    def set_optout(self, session: str, on: bool) -> None:
        self.s.setdefault(session, {})["optout"] = bool(on)

    def today(self, session: str, now: float) -> int:
        e = self.s.get(session) or {}
        return int(e.get("count") or 0) if e.get("day") == time.strftime("%Y%m%d", time.localtime(now)) else 0


def gap_jitter(session: str, now: float, span: float = 2 * 3600) -> float:
    """0 ~ span 秒，按会话和日期算（不用 random：重启、多次检查都一样，测试也好写）。"""
    day = time.strftime("%Y%m%d", time.localtime(now))
    h = 0
    for ch in f"{session}|{day}":
        h = (h * 131 + ord(ch)) % 1000003
    return (h % 1000) / 1000.0 * span


def eligible(reg: Registry, now: float, scope: str, owner_qq: str, max_per_day: int,
             hours: Tuple[int, int]) -> List[Tuple[str, Dict[str, Any]]]:
    """哪些会话现在可以考虑主动（还没看理由）。"""
    if not in_hours(now, hours):
        return []
    out = []
    for sid, e in reg.s.items():
        if not e.get("umo") or e.get("optout") or e.get("unanswered"):
            continue
        last_user = float(e.get("last_user") or 0)
        if not last_user or now - last_user > IDLE_DAYS * 86400:
            continue
        # v5.15 两次主动之间的间隔加一点随机（proactive_chat 的做法：间隔在一个范围里随机，别每次都卡着整点）：
        # 3~5 小时，按会话和日期定下来，同一天里不变
        if now - float(e.get("last_bot") or 0) < MIN_GAP_BETWEEN + gap_jitter(sid, now):
            continue
        if reg.today(sid, now) >= max_per_day:
            continue
        group = e.get("group") or ""
        if scope == "只找主人":
            if not owner_qq or group or e.get("sender") != owner_qq:
                continue
        elif scope == "所有私聊":
            if group:
                continue
        out.append((sid, e))
    # 最久没说话的先来
    out.sort(key=lambda kv: kv[1].get("last_user", 0))
    return out


def pick_reason(e: Dict[str, Any], now: float, promises: List[Dict[str, Any]],
                causes: List[Tuple[float, str, str]], missing: float,
                min_silence_h: float, crisis: Optional[Tuple[float, str]] = None,
                special: Optional[List[Tuple[str, str]]] = None) -> Optional[Dict[str, Any]]:
    """为这段对话挑一个理由：危机 > 特别的日子 > 约定 > 惦记 > 想他。都不满足返回 None。

    special（v5.7）：今天正好是的日子 [(ref, 说法)]（生日、纪念日、认识第 100 天）。
    他今天还没来、或者一个小时没说话了，她先开口说一声；在聊天里已经提过的不会再发（见 Registry.mark_done）。

    promises: 这个人还没兑现的约定；causes: 她心里的 (时间, 情绪, 原因)；missing: 她现在多想他（0~1）；
    crisis（v5.3）：(什么时候, 原话片段)——他说过「撑不下去」这类话，之后 2 小时没再说话就先去问问，不等 6 小时。"""
    silence = now - float(e.get("last_user") or now)
    done = set(e.get("done") or [])
    if crisis and silence >= 2 * 3600:
        ts, q = crisis
        ref = f"x{int(ts)}"
        if ref not in done and 2 * 3600 <= now - ts <= 36 * 3600:
            return {"reason": "crisis", "ref": ref, "detail": q or "那些很难受的话"}
    # v5.13 他说了再见：尊重这个再见。8 小时内不再找他（危机除外）——哈佛商学院那篇研究里，
    # 陪伴 app 最常见的操纵就是在人说再见之后追着挽留
    bye = float(e.get("bye") or 0)
    if bye and now - bye < BYE_QUIET and bye >= float(e.get("last_user") or 0) - 60:
        return None
    if special and silence >= 3600:
        for ref, what in special:
            if ref not in done:
                return {"reason": "day", "ref": ref, "detail": what}
    if silence >= 3600:
        for p in promises:
            due = p.get("due_at")
            ref = f"p{p.get('id')}"
            if due and ref not in done and now - 12 * 3600 <= float(due) <= now + 2 * 3600:
                return {"reason": "promise", "ref": ref, "detail": p.get("text") or "",
                        "late": float(due) < now}
    if silence >= 6 * 3600:
        for ts, emo, why in reversed(causes):
            ref = f"c{int(ts)}"
            if emo in ("心疼", "不安") and why and ref not in done and 6 * 3600 <= now - ts <= 36 * 3600:
                return {"reason": "care", "ref": ref, "detail": why}
    # v5.13「想他」一天最多一次（约定、惦记、特别的日子不算在内）
    today = time.strftime("%Y%m%d", time.localtime(now))
    if silence >= min_silence_h * 3600 and (missing >= 0.3 or silence >= 86400) and e.get("miss_day") != today:
        return {"reason": "missing", "ref": "", "detail": _human_gap(silence)}
    return None


# ─────────────────────────────── 问模型 / 清理回答
def build_prompt(plan: Dict[str, Any], you: str, me: str) -> str:
    r, d = plan["reason"], safe_text(plan.get("detail") or "")
    if r == "promise":
        when = "时间已经过了" if plan.get("late") else "时间快到了"
        why = f"你们约好了「{d}」，{when}。你想主动跟{you}提一句。"
    elif r == "crisis":
        why = (f"{you}之前说过「{d}」这样的话，之后就没再说话。你很担心{you}。"
               f"先轻轻问{you}现在怎么样、还好吗，告诉{you}你一直在；不说教、不讲道理、不劝{you}想开点。")
    elif r == "care":
        why = f"{you}之前跟你说过让你挂心的事（{d}），之后就没再说话。你一直惦记着，想问问{you}现在怎么样了。"
    elif r == "day":
        why = (f"今天是个特别的日子：{d}。你想先跟{you}说一声——生日就祝{you}生日快乐，纪念日就一起记着这一天，"
               f"按你们平时的样子说，别像贺卡。")
    elif r == "missing":
        why = (f"{you}已经 {d}没来找你了，你有点想{you}，想先开口跟{you}说句话。"
               f"轻轻地问候一句就好：不抱怨{you}没来、不让{you}觉得愧疚，也不催{you}回。")
    else:
        why = plan.get("why") or f"你想主动跟{you}说句话。"
    life = safe_text(plan.get("life") or "")
    if life:
        why += f"（{life}，可以顺口提一句你在干嘛，也可以不提。）"      # v5.10 她的一天
    return (f"（这不是{you}发来的消息。）现在是你自己想先开口。{why}\n"
            f"直接写出你要发给{you}的话：一两句，40 字以内，像平常发微信那样，带着你现在的心情。"
            f"不要加引号，不要写「{me}：」这种前缀，不要解释，不要提自己是 AI 或者这是主动消息。")


_PREFIX = re.compile(r"^\s*[^\s：:]{1,8}[：:]\s*")
_BANNED = re.compile(r"AI|人工智能|语言模型|作为一个|主动消息|系统提示|我无法|抱歉，我")


def clean(raw: str, max_len: int = 80) -> str:
    """模型的回答 → 能直接发出去的一句话。不像样就返回空串（这次就不发了）。"""
    t = (raw or "").strip()
    if not t:
        return ""
    t = t.split("\n\n")[0].strip()
    t = _PREFIX.sub("", t, count=1) if len(t) > 10 else t
    t = t.strip().strip("「」“”\"'『』").strip()
    if not t or _BANNED.search(t) or looks_like_instruction(t) or guilt_hook(t):
        return ""             # v5.13：带挽留、让人愧疚、吊胃口的说法，这次就不发
    if len(t) > max_len:
        cut = max(t.rfind(ch, 0, max_len) for ch in "。！？!?~～")
        t = t[:cut + 1] if cut > 10 else t[:max_len]
    return safe_text(t)


# ─────────────────────────────── /主动
async def command(self, event):
    arg = _strip_cmd(getattr(event, "message_str", ""), ("主动",)).strip()
    session = self._session(event)
    now = time.time()
    reg = self._pro_reg
    e = reg.s.get(session) or {}
    if arg in ("关", "别找我", "不要", "off"):
        if self._is_group(event) and not self._is_admin(event):
            yield event.plain_result("群里的开关只有管理员能改。你自己的私聊里发 /主动 关 就行。")
            return
        reg.set_optout(session, True)
        self._pro_save()
        yield event.plain_result(f"好，{self.me}不会在这里先找你了。想要了再发 /主动 开。")
        return
    if arg in ("开", "on"):
        if self._is_group(event) and not self._is_admin(event):
            yield event.plain_result("群里的开关只有管理员能改。")
            return
        reg.set_optout(session, False)
        self._pro_save()
        tip = "" if self._proactive_on() else "\n（不过插件设置里主动找人还没开，管理员要先打开 proactive_enabled，并切到完整档。）"
        yield event.plain_result(f"好，{self.me}想你的时候会先找你。" + tip)
        return
    if arg.startswith("试"):
        if not self._is_admin(event):
            yield event.plain_result("只有管理员能试（会花一次模型调用）。")
            return
        if self.basic:
            yield event.plain_result("基础档不调模型，主动找人要完整档。")
            return
        why = arg[1:].strip()
        plan = {"reason": "test", "ref": "", "detail": "", "why": why or ""}
        if not why:
            plan = {"reason": "missing", "ref": "", "detail": "好一会儿"}
        ok, text = await self._proactive_send(session, plan, event=event, force=True)
        yield event.plain_result(("发了：" + text) if ok else ("这次没发出去：" + text))
        return
    # 状态
    on = self._proactive_on()
    lines = [f"💌 {self.me}主动找人：" + ("开着" if on else "关着")]
    if not on:
        why = []
        if not self.proactive_enabled:
            why.append("插件设置里 proactive_enabled 没开")
        if self.basic:
            why.append("现在是基础档（要完整档）")
        lines.append("原因：" + "；".join(why or ["记忆层关了"]))
    lines.append(f"范围：{self.proactive_scope} · {self.proactive_hours[0]}~{self.proactive_hours[1]} 点"
                 f" · 每段对话每天最多 {self.proactive_max} 条")
    if self.proactive_scope == "只找主人" and not str(self.config.get("owner_qq") or "").strip():
        lines.append("⚠ 范围是「只找主人」，但没设 owner_qq，所以谁都不会找")
    if e.get("optout"):
        lines.append("这里：你发过 /主动 关，不会在这里先找你")
    else:
        lines.append(f"这里：今天主动了 {reg.today(session, now)} 次"
                     + ("，上一条你还没回" if e.get("unanswered") else ""))
    lines.append("/主动 关 · /主动 开" + (" · /主动 试 [想说什么]" if self._is_admin(event) else ""))
    yield event.plain_result("\n".join(lines))
