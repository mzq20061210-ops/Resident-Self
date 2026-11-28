"""她的一天：每天一份作息 + 今天她自己说过在做什么。纯规则、不调模型，基础档也有。（v5.10）

为什么要有：他问「在干嘛」，模型每次当场编——三点说在上课，十分钟后说在追剧，晚上又说今天一直在家。
陪伴型 bot 很容易在这种小事上出戏。参考的做法：
- 斯坦福小镇（Generative Agents）：每个角色每天先排一份日程，之后说的做的都照着它
- AstrBot 社区几个「拟人 / 生活状态」插件：bot 有连续的状态和每天的日程，问起来对得上
这里不调模型：按她的身份（学生 / 上班族 / 自由职业 / 宅在家）挑模板，每个时段几个备选，
按「日期」定随机数，同一天怎么问都是同一份；每天不一样。想自己写就放一个 life.md。

她自己在回复里说过的（「我在追剧呢」「我午饭吃的牛肉面」），记成今天的事，之后两小时内
别人再问，她会看到「我刚才说过在追剧」。只留今天的，凌晨 4 点清掉——这是此刻的状态，
跟 selfmem.py 记的「长期成立的」分开。

life.md 写法（放在 self.md 旁边，可选）：
    [工作日]
    7:30 起床
    8:00-12:00 上课 / 自习 / 在图书馆
    12:00-13:00 吃午饭
    [周末]
    10:00 起床
    ...
一行一个时段：开始-结束 活动（几个备选用 / 隔开）；只写开始时间就到下一行开始为止。
没写 [工作日] / [周末] 的，两种日子都用这一份。
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

# ── 模板：(开始, 结束, 备选)。时间是 小时.分钟 写成 "7:30"。最后一段可以跨过午夜（到 24:00 为止，之后算睡着）
_T = Tuple[str, str, Tuple[str, ...]]

PROFILES: Dict[str, Dict[str, List[_T]]] = {
    "学生": {
        "work": [
            ("0:00", "7:20", ("在睡觉",)),
            ("7:20", "8:00", ("刚起床在洗漱", "在宿舍楼下买早饭", "赖床，闹钟响了第三遍")),
            ("8:00", "11:50", ("在上课", "在上专业课", "在上一节很无聊的大课", "在图书馆自习")),
            ("11:50", "13:00", ("在食堂吃午饭", "跟室友在外面吃饭", "点了外卖在宿舍吃")),
            ("13:00", "14:00", ("在宿舍午睡", "趴在桌上眯一会儿", "刷手机")),
            ("14:00", "17:30", ("在上课", "在图书馆写作业", "在实验室", "在上体育课")),
            ("17:30", "19:00", ("在吃晚饭", "在操场散步", "跟室友去吃好吃的")),
            ("19:00", "22:30", ("在宿舍写作业", "在图书馆", "在追剧", "在社团活动", "跟室友打游戏")),
            ("22:30", "24:00", ("洗完澡躺床上了", "在被窝里刷手机", "准备睡了")),
        ],
        "rest": [
            ("0:00", "9:30", ("在睡觉",)),
            ("9:30", "11:00", ("刚睡醒", "赖在床上不想起", "在吃早午饭")),
            ("11:00", "13:30", ("跟室友出去逛街", "在宿舍追剧", "在外面吃饭")),
            ("13:30", "17:30", ("在宿舍睡午觉", "在图书馆", "在逛街", "在看电影", "在打游戏")),
            ("17:30", "19:30", ("在吃晚饭", "在外面吃好吃的")),
            ("19:30", "23:30", ("在追剧", "在打游戏", "跟室友聊天", "在看小说")),
            ("23:30", "24:00", ("躺床上了", "准备睡了")),
        ],
    },
    "上班族": {
        "work": [
            ("0:00", "7:30", ("在睡觉",)),
            ("7:30", "8:30", ("刚起床在洗漱", "在吃早饭", "在挤地铁")),
            ("8:30", "9:15", ("在通勤路上", "在地铁上", "刚到公司")),
            ("9:15", "12:00", ("在上班", "在开会", "在忙工作")),
            ("12:00", "13:30", ("在吃午饭", "跟同事在外面吃饭", "在工位上午休")),
            ("13:30", "18:30", ("在上班", "在开会", "在赶一个活", "在摸鱼")),
            ("18:30", "19:30", ("在下班路上", "在地铁上", "刚到家")),
            ("19:30", "20:30", ("在吃晚饭", "在做饭", "点了外卖在吃")),
            ("20:30", "23:00", ("在追剧", "在敷面膜", "在玩手机", "在看书", "在打游戏")),
            ("23:00", "24:00", ("洗完澡躺床上了", "准备睡了")),
        ],
        "rest": [
            ("0:00", "9:30", ("在睡觉",)),
            ("9:30", "11:30", ("刚睡醒", "赖在床上", "在做早午饭")),
            ("11:30", "13:30", ("在吃饭", "在外面逛", "在收拾屋子")),
            ("13:30", "17:30", ("在家睡午觉", "在逛街", "在咖啡店坐着", "在看电影", "在打扫卫生")),
            ("17:30", "19:30", ("在做饭", "在外面吃饭")),
            ("19:30", "23:30", ("在追剧", "在打游戏", "在看书", "窝在沙发上")),
            ("23:30", "24:00", ("躺床上了", "准备睡了")),
        ],
    },
    "自由职业": {
        "work": [
            ("0:00", "9:00", ("在睡觉",)),
            ("9:00", "10:30", ("刚起床", "在吃早饭", "在冲咖啡")),
            ("10:30", "12:30", ("在赶稿", "在干活", "在回消息")),
            ("12:30", "14:00", ("在吃午饭", "在做饭")),
            ("14:00", "18:00", ("在赶稿", "在干活", "在咖啡店干活", "卡住了在发呆")),
            ("18:00", "19:30", ("在吃晚饭", "出门散步")),
            ("19:30", "24:00", ("在追剧", "在看书", "还在赶稿", "在打游戏")),
        ],
    },
    "宅家": {
        "work": [
            ("0:00", "8:30", ("在睡觉",)),
            ("8:30", "10:00", ("刚起床", "在吃早饭", "赖在床上")),
            ("10:00", "12:00", ("在看书", "在收拾房间", "在追剧", "在晒太阳")),
            ("12:00", "13:30", ("在做饭", "在吃午饭")),
            ("13:30", "15:00", ("在睡午觉", "在发呆")),
            ("15:00", "18:00", ("在看书", "在画画", "在追剧", "出门散步了", "在听歌")),
            ("18:00", "19:30", ("在做晚饭", "在吃晚饭")),
            ("19:30", "23:00", ("在追剧", "在玩游戏", "在看小说", "在听歌")),
            ("23:00", "24:00", ("躺床上了", "准备睡了")),
        ],
    },
}
PROFILE_NAMES = ("自动",) + tuple(PROFILES)

_HINT = (("学生", r"大学|学生|上课|高中|初中|读书|宿舍|考研|研究生|大[一二三四]|学校|同学|社团"),
         ("上班族", r"上班|公司|同事|打工|职员|工作室|程序员|设计师|护士|老师|白领|社畜|实习"),
         ("自由职业", r"画师|自由职业|写手|作家|主播|up主|UP主|插画|接稿|摄影师"))


def guess_profile(persona: str) -> str:
    """从 self.md 猜她是学生 / 上班族 / 自由职业；都不像就当宅在家（最不容易跟人设打架）。"""
    p = persona or ""
    best, n_best = "宅家", 0
    for name, pat in _HINT:
        n = len(re.findall(pat, p))
        if n > n_best:
            best, n_best = name, n
    return best


def _hm(s: str) -> int:
    h, _, m = s.partition(":")
    return int(h) * 60 + int(m or 0)


def _fmt(mins: int) -> str:
    mins = max(0, min(mins, 24 * 60))
    return f"{mins // 60}:{mins % 60:02d}"


def parse_life(raw: str) -> Dict[str, List[_T]]:
    """life.md → {"work": [...], "rest": [...]}。读不出就返回空。"""
    out: Dict[str, List[_T]] = {}
    cur = "both"
    rows: Dict[str, List[Tuple[int, Optional[int], Tuple[str, ...]]]] = {}
    for line in (raw or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = re.match(r"^[\[【](.+?)[\]】]$", s)
        if m:
            name = m.group(1)
            cur = "work" if re.search(r"工作日|平时|上课|上班", name) else "rest" if re.search(r"周末|休息|假", name) else "both"
            continue
        m = re.match(r"^(\d{1,2})[:：点](\d{0,2})\s*(?:[-~～到]\s*(\d{1,2})[:：点](\d{0,2}))?\s+(.+)$", s)
        if not m:
            continue
        a = int(m.group(1)) * 60 + int(m.group(2) or 0)
        b = (int(m.group(3)) * 60 + int(m.group(4) or 0)) if m.group(3) else None
        acts = tuple(x.strip() for x in re.split(r"\s*[/／|｜、]\s*", m.group(5)) if x.strip())[:8]
        if acts and 0 <= a < 24 * 60:
            rows.setdefault(cur, []).append((a, b, acts))
    for key, lst in rows.items():
        lst.sort(key=lambda x: x[0])
        slots: List[_T] = []
        for i, (a, b, acts) in enumerate(lst):
            nxt = lst[i + 1][0] if i + 1 < len(lst) else 24 * 60
            end = b if b is not None else nxt
            if end <= a:
                end = nxt if nxt > a else 24 * 60
            end = min(end, nxt) if i + 1 < len(lst) else end      # 跟下一段重叠的，截到下一段开始
            slots.append((_fmt(a), _fmt(end), acts))
            if end < nxt:                                        # 两段中间空着：别让她这段时间不知道自己在干嘛
                slots.append((_fmt(end), _fmt(nxt), ("没什么事，在歇着",)))
        if slots and _hm(slots[0][0]) > 0:
            slots.insert(0, ("0:00", slots[0][0], ("在睡觉",)))
        if key == "both":
            out.setdefault("work", slots)
            out.setdefault("rest", slots)
        else:
            out[key] = slots
    if "work" in out and "rest" not in out:
        out["rest"] = out["work"]
    if "rest" in out and "work" not in out:
        out["work"] = out["rest"]
    return out


def to_text(slots_by_kind: Dict[str, List[_T]]) -> str:
    """作息 → life.md 的写法（面板上「自己写」时先拿当前这份当底稿）。"""
    out: List[str] = []
    work, rest = slots_by_kind.get("work") or [], slots_by_kind.get("rest") or []
    parts = [("工作日", work)] + ([("周末", rest)] if rest and rest != work else [])
    for name, slots in parts:
        if len(parts) > 1:
            out.append(f"[{name}]")
        for a, b, acts in slots:
            if a == "0:00" and acts == ("在睡觉",):
                continue                 # 开头那段睡觉读的时候会自己补上
            out.append(f"{a}-{b} " + " / ".join(acts))
        out.append("")
    return "\n".join(out).strip() + "\n"


def _seed(day: str, salt: str, i: int) -> int:
    return int(hashlib.md5(f"{day}|{salt}|{i}".encode("utf-8")).hexdigest()[:8], 16)


def _day0(now: float) -> float:
    """「她的一天」从凌晨 4 点算起（熬夜到两点还算昨天）。"""
    lt = time.localtime(now - 4 * 3600)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


def day_key(now: float) -> str:
    return time.strftime("%Y%m%d", time.localtime(_day0(now) + 6 * 3600))


def is_rest_day(now: float, holiday: bool = False) -> bool:
    lt = time.localtime(now)
    return holiday or lt.tm_wday >= 5


def plan_for(now: float, slots_by_kind: Dict[str, List[_T]], salt: str = "",
             holiday: bool = False) -> List[Tuple[int, int, str]]:
    """今天的作息：[(开始分钟, 结束分钟, 在做什么)]。同一天、同一个 salt 永远是同一份。"""
    day = day_key(now)
    kind = "rest" if is_rest_day(now, holiday) and "rest" in slots_by_kind else "work"
    slots = slots_by_kind.get(kind) or slots_by_kind.get("work") or []
    out = []
    for i, (a, b, acts) in enumerate(slots):
        act = acts[_seed(day, salt, i) % len(acts)] if acts else ""
        out.append((_hm(a), _hm(b), act))
    return out


def now_slot(plan: List[Tuple[int, int, str]], now: float) -> Tuple[int, Optional[Tuple[int, int, str]]]:
    """现在落在哪一段（下标, 那一段）。"""
    lt = time.localtime(now)
    m = lt.tm_hour * 60 + lt.tm_min
    for i, s in enumerate(plan):
        if s[0] <= m < s[1]:
            return i, s
    return -1, None


# ── 她自己说的「此刻 / 今天」
_ME_NOW = re.compile(
    r"我(?:现在|正在|这会儿|这会|刚刚|刚才|刚|在)\s*(?:在)?\s*"
    r"((?:上课|自习|上班|开会|加班|摸鱼|洗完?澡|洗完?头|洗漱|吃完?饭|吃早饭|吃午饭|吃晚饭|做饭|睡觉|午睡|赖床|起床|到家|"
    r"追剧|看剧|看书|看小说|看电影|打游戏|玩游戏|画画|写作业|写代码|赶稿|逛街|散步|跑步|健身|"
    r"敷面膜|收拾|打扫|听歌|练琴|学习|复习|考试|排队|坐地铁|坐车|回家|下班|下课|躺着|发呆)[^，。！？!?~～…]{0,10})")
_ME_ATE = re.compile(r"我(?:今天)?(早饭|早餐|午饭|中午|晚饭|晚上|夜宵)?\s*(?:吃了|吃的是|吃的|喝了)\s*([^，。！？!?~～…]{1,10})")
_ME_PLACE = re.compile(r"我(?:现在|正)?在\s*((?:图书馆|宿舍|教室|公司|家里|家|食堂|外面|咖啡店|地铁上|路上|商场|超市|医院|健身房|实验室)[^，。！？!?~～…]{0,6})")
_SKIP = re.compile(r"吗\s*$|如果|要是|假如|你|想不想|要不要|会不会|等会|待会|一会儿?要|明天|昨天")


def said_now(reply: str) -> List[Tuple[str, str]]:
    """她的回复里关于「我此刻 / 今天」的话 → [(类别, 原话片段)]。类别：doing / ate / place。"""
    out: List[Tuple[str, str]] = []
    for sent in re.split(r"[，,；;。！？!?~～…\n]+", reply or ""):
        s = sent.strip()
        if not s or _SKIP.search(s):
            continue
        for cat, pat in (("doing", _ME_NOW), ("place", _ME_PLACE)):
            m = pat.search(s)
            if m:
                frag = m.group(1).strip("，, 呢呀啦哦嘛")
                if 2 <= len(frag) <= 14:
                    out.append((cat, "在" + frag if cat == "place" else frag))
                break
        m = _ME_ATE.search(s)
        if m:
            meal = {"早餐": "早饭", "中午": "午饭", "晚上": "晚饭"}.get(m.group(1) or "", m.group(1) or "")
            food = m.group(2).strip("，, 呢呀啦哦嘛了")
            if 1 <= len(food) <= 10:
                out.append(("ate", f"{meal}吃了{food}" if meal else f"吃了{food}"))
    return out[:3]


_ASKED = re.compile(r"在干嘛|在干什么|干嘛呢|干啥呢|在做什么|在忙|忙吗|忙不忙|忙啥|在哪|吃了吗|吃饭了|吃了没|吃的什么|吃啥了|"
                    r"睡了吗|睡了没|醒了吗|起床了|起了吗|下课了|下班了|放学|今天过得|今天怎么样|你今天|你呢|你那边|有空吗|方便吗")


def asked_about_her(q: str) -> bool:
    return bool(_ASKED.search(q or ""))


def _zai(t: str) -> str:
    """「追剧」→「在追剧」；「刚洗完澡」「下课」「在宿舍」照旧。"""
    return t if re.match(r"在|正在|刚|洗完|吃完|下课|下班|到家|起床|躺", t) else "在" + t


CATS = {"doing": "在做什么", "place": "在哪", "ate": "吃了什么"}


class Life:
    """她的一天。状态（今天说过的、换过几次）存在 state 表里，跟谁聊都是同一个她。"""

    KEY = "life"

    def __init__(self, raw: str = ""):
        try:
            d = json.loads(raw or "{}")
        except (ValueError, TypeError):
            d = {}
        d = d if isinstance(d, dict) else {}
        self.day = str(d.get("day") or "")
        self.salt = str(d.get("salt") or "")
        self.said: List[Dict[str, Any]] = [x for x in (d.get("said") or []) if isinstance(x, dict)]
        for k, x in enumerate(self.said, 1):
            x.setdefault("id", k)
        self.dirty = False

    def dump(self) -> str:
        self.dirty = False
        return json.dumps({"day": self.day, "salt": self.salt, "said": self.said[-12:]}, ensure_ascii=False)

    def _roll(self, now: float) -> None:
        dk = day_key(now)
        if self.day != dk:
            self.day, self.said, self.dirty = dk, [], True
            if self.salt.startswith("reroll:"):
                self.salt = ""           # 「换一份」只管当天

    def reroll(self, now: float) -> None:
        self._roll(now)
        self.salt = "reroll:" + str(int(now))
        self.dirty = True

    def observe(self, reply: str, now: float) -> List[Tuple[str, str]]:
        self._roll(now)
        got = said_now(reply)
        for cat, text in got:
            last = next((x for x in reversed(self.said) if x.get("cat") == cat), None)
            if last and last.get("text") == text:
                last["ts"] = now
            else:
                self.said.append({"cat": cat, "text": text, "ts": now, "id": self._next_id()})
            self.dirty = True
        self.said = self.said[-12:]
        return got

    def add(self, cat: str, text: str, now: float) -> bool:
        """面板上替她补一句（「在追剧」「午饭吃了面」）。"""
        self._roll(now)
        text = (text or "").strip()[:20]
        if cat not in CATS or not text:
            return False
        self.said.append({"cat": cat, "text": text, "ts": now, "id": self._next_id()})
        self.said = self.said[-12:]
        self.dirty = True
        return True

    def _next_id(self) -> int:
        return max([int(x.get("id") or 0) for x in self.said] or [0]) + 1

    def remove(self, sid: int) -> bool:
        """按编号删一句（同一句回复里说的几件事时间一样，不能按时间删）。"""
        n = len(self.said)
        self.said = [x for x in self.said if int(x.get("id") or 0) != int(sid)]
        self.dirty = self.dirty or len(self.said) != n
        return len(self.said) != n

    def clear(self) -> int:
        n = len(self.said)
        self.said, self.dirty = [], True
        return n

    def recent(self, now: float, within: float = 2 * 3600) -> Dict[str, Dict[str, Any]]:
        """每一类最近一条（「在做什么」「在哪」只看两小时内的，吃了什么看今天的）。"""
        self._roll(now)
        out: Dict[str, Dict[str, Any]] = {}
        for x in self.said:
            cat = x.get("cat")
            if cat in ("doing", "place") and now - float(x.get("ts") or 0) > within:
                continue
            out[cat] = x
        return out

    def lines(self, now: float, slots_by_kind: Dict[str, List[_T]], holiday: bool = False,
              asked: bool = False) -> List[str]:
        """注入用：现在在做什么（她自己刚说过的优先）、待会儿要干嘛、今天说过吃了什么。"""
        self._roll(now)
        plan = plan_for(now, slots_by_kind, self.salt, holiday)
        i, cur = now_slot(plan, now)
        rec = self.recent(now)
        out: List[str] = []
        hh = time.strftime("%H:%M", time.localtime(now))
        if "doing" in rec or "place" in rec:
            bits = [_zai(rec[c]["text"]) for c in ("doing", "place") if c in rec]
            t0 = time.strftime("%H:%M", time.localtime(float(max(rec[c]["ts"] for c in rec if c in ("doing", "place")))))
            out.append(f"我{t0}跟人说过我{'，'.join(bits)}，现在（{hh}）要么还在，要么顺着往下说，别说成别的事")
        elif cur and "睡" in cur[2] and cur[0] < 9 * 60:
            out.append(f"这个点（{hh}）我本来在睡觉，是被消息叫醒了，或者还没睡着")
        elif cur:
            nxt = plan[i + 1] if 0 <= i < len(plan) - 1 else None
            line = f"我这会儿（{hh}）{cur[2]}"
            if nxt and nxt[2] != cur[2] and asked:
                line += f"，{_fmt(nxt[0])}以后{nxt[2]}"
            out.append(line)
        if "ate" in rec:
            out.append(f"今天我说过{rec['ate']['text']}")
        return out

    def plan_rows(self, now: float, slots_by_kind: Dict[str, List[_T]], holiday: bool = False) -> List[Dict[str, Any]]:
        """面板用：[{start, end, act, now}]。"""
        self._roll(now)
        plan = plan_for(now, slots_by_kind, self.salt, holiday)
        i, _ = now_slot(plan, now)
        return [{"start": _fmt(a), "end": _fmt(b), "act": act, "now": k == i} for k, (a, b, act) in enumerate(plan)]

    def timeline(self, now: float, slots_by_kind: Dict[str, List[_T]], holiday: bool = False) -> List[str]:
        """/日程 看：今天一整天，现在那段标 ▶。"""
        self._roll(now)
        plan = plan_for(now, slots_by_kind, self.salt, holiday)
        i, _ = now_slot(plan, now)
        return [("▶ " if k == i else "   ") + f"{_fmt(a)}-{_fmt(b)} {act}" for k, (a, b, act) in enumerate(plan)]
