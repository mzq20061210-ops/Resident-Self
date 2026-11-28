"""v5.7 日子：今天几号、星期几、几点，节日（含农历），生日 / 纪念日，认识第几天。

纯标准库、纯函数，不碰数据库、不调模型。存取在 main.py（state 表里每人一份 JSON）。

- 农历（v5.8）：1930～2100 年的公历 ⇄ 农历，自己按天文算法算的表（见下面的说明）。
  农历节日（春节、除夕、元宵、端午、七夕、中秋、重阳）和农历生日都靠它。
- 生日 / 纪念日：公历、农历都认（「农历三月初八」「阴历八月十五」）。
"""

from __future__ import annotations

import bisect
import datetime as _dt
import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

WEEK = "一二三四五六日"

# ─────────────────────────────── v5.8 农历（1930～2100）
# 自己按天文算法算的：Meeus 的新月 + 太阳视黄经求中气，东八区，按时宪历规则（冬至所在月为十一月，
# 两个十一月之间有 13 个月时，第一个没有中气的月是闰月）。跟开源农历表（1900～2049，
# 网上流传的 lunarInfo）逐年比过：1930～2049 年除了 4 年各差一个月的大小（1954、1956、1978、1996，
# 天文新月离半夜还差 9 分钟～7 小时，按天文算的才对）和 2033 年（老表是闰七月，按 2017 年的国家标准
# 《农历的编算和颁行》应为闰十一月），全部一致。2057、2097 年各有一次新月离半夜不到 1 分钟，那两个月的初一可能差一天。
# 编码跟 lunarInfo 一样：低 4 位 = 闰几月（0 = 不闰），0x10000>>m 位 = m 月是大月（30 天），0x10000 = 闰月是大月。
LUNAR_FIRST_YEAR = 1930
LUNAR_BASE = _dt.date(1930, 1, 30)     # 1930 年正月初一
_LUNAR_HEX = ("6566,d4a0,ea50,16a95,5ad0,2b60,186e3,92e0,1c8d7,c950,d4a0,1d8a6,b550,56a0,1a5b4,25d0,92d0,d2b2,a"
              "950,b557,6ca0,b550,15355,4da0,a5b0,14573,52b0,a9a8,e950,6aa0,aea6,ab50,4b60,aae4,a570,5260,f263,"
              "d950,5b57,56a0,96d0,4dd5,4ad0,a4d0,d4d4,d250,d558,b540,b6a0,195a6,95b0,49b0,a974,a4b0,b27a,6a50,"
              "6d40,af46,ab60,9570,4af5,4970,64b0,74a3,ea50,6b58,5ac0,ab60,96d5,92e0,c960,d954,d4a0,da50,7552,5"
              "6a0,abb7,25d0,92d0,cab5,a950,b4a0,baa4,ad50,55d9,4ba0,a5b0,15176,52b0,a930,7954,6aa0,ad50,5b52,4"
              "b60,a6e6,a4e0,d260,ea65,d530,5aa0,76a3,96d0,4afb,4ad0,a4d0,1d0b6,d250,d520,dd45,b5a0,56d0,55b2,4"
              "9b0,a577,a4b0,aa50,1b255,6d20,ada0,14b63,9370,49f8,4970,64b0,168a6,ea50,6aa0,1a6c4,aae0,92e0,d2e"
              "3,c960,d557,d4a0,da50,5d55,56a0,a6d0,55d4,52d0,a9b8,a950,b4a0,b6a6,ad50,55a0,aba4,a5b0,52b0,b273"
              ",6930,7337,6aa0,ad50,14b55,4b60,a570,54e4,d160,e968,d520,daa0,16aa6,56d0,4ae0,a9d4,a2d0,d150,f25"
              "2,d520")
_LUNAR_INFO = [int(x, 16) for x in _LUNAR_HEX.split(",")]
LUNAR_LAST_YEAR = LUNAR_FIRST_YEAR + len(_LUNAR_INFO) - 1
_LUNAR_STARTS: List[_dt.date] = []
_d = LUNAR_BASE
for _info in _LUNAR_INFO:
    _LUNAR_STARTS.append(_d)
    _d = _d + _dt.timedelta(days=sum(29 + bool(_info & (0x10000 >> _m)) for _m in range(1, 13))
                            + ((30 if _info & 0x10000 else 29) if _info & 15 else 0))
del _d, _info

LUNAR_MONTH_NAMES = ["正", "二", "三", "四", "五", "六", "七", "八", "九", "十", "冬", "腊"]
_DAY_TENS = ["初", "十", "廿", "三"]
_CN_NUM = "一二三四五六七八九十"


def lunar_months(year: int) -> List[Tuple[int, bool, int]]:
    """农历某年的各月：[(几月, 是不是闰月, 天数)]。年份超出范围返回 []。"""
    i = year - LUNAR_FIRST_YEAR
    if not 0 <= i < len(_LUNAR_INFO):
        return []
    info = _LUNAR_INFO[i]
    leap = info & 15
    out = []
    for m in range(1, 13):
        out.append((m, False, 30 if info & (0x10000 >> m) else 29))
        if m == leap:
            out.append((m, True, 30 if info & 0x10000 else 29))
    return out


def solar_to_lunar(day: _dt.date) -> Optional[Tuple[int, int, bool, int]]:
    """公历 → (农历年, 月, 是否闰月, 日)。超出 1930～2100 返回 None。"""
    i = bisect.bisect_right(_LUNAR_STARTS, day) - 1
    if i < 0 or i >= len(_LUNAR_STARTS):
        return None
    y = LUNAR_FIRST_YEAR + i
    cur = _LUNAR_STARTS[i]
    for m, leap, n in lunar_months(y):
        if day < cur + _dt.timedelta(days=n):
            return y, m, leap, (day - cur).days + 1
        cur += _dt.timedelta(days=n)
    return None


def lunar_to_solar(year: int, month: int, day: int, leap: bool = False, strict: bool = False) -> Optional[_dt.date]:
    """农历 → 公历。这一年没有这个闰月就用平月；这个月只有 29 天、要的是三十就用廿九（strict=True 时返回 None）。"""
    ms = lunar_months(year)
    if not ms or not 1 <= month <= 12 or not 1 <= day <= 30:
        return None
    if leap and not any(m == month and lp for m, lp, _ in ms):
        if strict:
            return None
        leap = False
    cur = _LUNAR_STARTS[year - LUNAR_FIRST_YEAR]
    for m, lp, n in ms:
        if m == month and lp == leap:
            if day > n:
                if strict:
                    return None
                day = n
            return cur + _dt.timedelta(days=day - 1)
        cur += _dt.timedelta(days=n)
    return None


def lunar_name(month: int, day: int, leap: bool = False) -> str:
    """(8, 15) → 八月十五；(1, 1) → 正月初一；(12, 23) → 腊月廿三。"""
    mname = ("闰" if leap else "") + LUNAR_MONTH_NAMES[month - 1] + "月"
    if day == 10:
        dname = "初十"
    elif day == 20:
        dname = "二十"
    elif day == 30:
        dname = "三十"
    else:
        dname = _DAY_TENS[day // 10] + _CN_NUM[day % 10 - 1]
    return mname + dname


_LUNAR_FEST_DEF = {"春节": (1, 1), "元宵": (1, 15), "端午": (5, 5), "七夕": (7, 7), "中秋": (8, 15), "重阳": (9, 9)}


def _lunar_festivals(year: int) -> Dict[str, Tuple[int, int]]:
    """公历 year 年里的农历节日。除夕 = 这年春节的前一天（春节最早 1 月 21 日，除夕总在同一个公历年）。"""
    out: Dict[str, Tuple[int, int]] = {}
    for name, (m, d) in _LUNAR_FEST_DEF.items():
        s = lunar_to_solar(year, m, d)
        if s:
            out[name] = (s.month, s.day)
    ny = lunar_to_solar(year, 1, 1)
    if ny is not None:
        e = ny - _dt.timedelta(days=1)
        out["除夕"] = (e.month, e.day)
    return out


class _LunarFestTable(dict):
    """LUNAR_FESTIVALS[年] → {节日: (公历月, 日)}。按需算，1930～2100。"""

    def __missing__(self, year):
        v = _lunar_festivals(year) if isinstance(year, int) and LUNAR_FIRST_YEAR <= year <= LUNAR_LAST_YEAR else {}
        self[year] = v
        return v

    def get(self, year, default=None):
        v = self[year]
        return v if v else default


LUNAR_FESTIVALS: Dict[int, Dict[str, Tuple[int, int]]] = _LunarFestTable()

SOLAR_FESTIVALS: Dict[Tuple[int, int], str] = {
    (1, 1): "元旦", (2, 14): "情人节", (3, 8): "妇女节", (4, 1): "愚人节", (5, 1): "劳动节",
    (5, 20): "520", (6, 1): "儿童节", (9, 10): "教师节", (10, 1): "国庆节", (10, 31): "万圣夜",
    (11, 11): "双十一", (12, 24): "平安夜", (12, 25): "圣诞节", (12, 31): "跨年夜",
}

KINDS = ("生日", "纪念日", "其他")
MILESTONE_DAYS = (100, 200, 300, 500, 520, 666, 777, 999, 1000, 1314, 1500, 2000, 3000)


def _nth_weekday(y: int, m: int, weekday: int, n: int) -> _dt.date:
    """y 年 m 月第 n 个星期几（weekday：0 = 周一）。"""
    d = _dt.date(y, m, 1)
    d += _dt.timedelta(days=(weekday - d.weekday()) % 7)
    return d + _dt.timedelta(days=7 * (n - 1))


def festivals(day: _dt.date) -> List[str]:
    """这一天是什么节（可能有好几个）。"""
    out: List[str] = []
    for name, (m, d) in (LUNAR_FESTIVALS.get(day.year) or {}).items():
        if (day.month, day.day) == (m, d):
            out.append(name if name.endswith("夕") or name in ("春节",) else name + "节")
    s = SOLAR_FESTIVALS.get((day.month, day.day))
    if s:
        out.append(s)
    if day == _nth_weekday(day.year, 5, 6, 2):
        out.append("母亲节")
    if day == _nth_weekday(day.year, 6, 6, 3):
        out.append("父亲节")
    return out


def festival_soon(day: _dt.date, within: int = 2) -> Optional[Tuple[int, str]]:
    """接下来 within 天里最近的一个「大」节（只看春节、除夕、七夕、中秋、情人节、520、平安夜、圣诞、跨年）。"""
    big = {"春节", "除夕", "七夕", "七夕节", "中秋节", "情人节", "520", "平安夜", "圣诞节", "跨年夜", "元宵节"}
    for k in range(1, within + 1):
        for f in festivals(day + _dt.timedelta(days=k)):
            if f in big:
                return k, f
    return None


def part_of_day(hour: int) -> str:
    if hour < 5:
        return "凌晨"
    if hour < 8:
        return "早上"
    if hour < 11:
        return "上午"
    if hour < 13:
        return "中午"
    if hour < 17:
        return "下午"
    if hour < 19:
        return "傍晚"
    if hour < 23:
        return "晚上"
    return "深夜"


def _h12(hour: int) -> int:
    h = hour % 12
    return 12 if h == 0 else h


def today_line(now: Optional[float] = None) -> str:
    """「现在是 11月26日 星期四 下午3点。今天是中秋节。」——模型自己不知道今天几号。"""
    t = time.localtime(now if now is not None else time.time())
    day = _dt.date(t.tm_year, t.tm_mon, t.tm_mday)
    line = f"现在是{t.tm_mon}月{t.tm_mday}日 星期{WEEK[day.weekday()]} {part_of_day(t.tm_hour)}{_h12(t.tm_hour)}点。"
    fs = festivals(day)
    if fs:
        line += "今天是" + "、".join(fs) + "。"
    else:
        soon = festival_soon(day)
        if soon:
            line += ("明天" if soon[0] == 1 else "后天") + f"就是{soon[1]}了。"
    return line


# ─────────────────────────────── 生日 / 纪念日
_DATE_FULL = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*[日号]?")
_DATE_MD = re.compile(r"(?<!\d)(\d{1,2})\s*(?:月\s*(\d{1,2})\s*[日号]?|[-/]\s*(\d{1,2})(?!\d))")


def parse_date(text: str) -> Optional[Tuple[int, int, int]]:
    """「2024-05-20」「2024年5月20日」「5月20日」「5/20」→ (年 或 0, 月, 日)。认不出返回 None。"""
    s = (text or "").strip()
    m = _DATE_FULL.search(s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = _DATE_MD.search(s)
        if not m:
            return None
        y, mo, d = 0, int(m.group(1)), int(m.group(2) or m.group(3))
    try:
        _dt.date(y or 2024, mo, d)          # 2024 是闰年：2 月 29 日也能记
    except ValueError:
        return None
    if y and not (1900 <= y <= 2100):
        return None
    return y, mo, d


_LUNAR_RE = re.compile(
    r"(?:农历|阴历|旧历|老历)\s*(?:(\d{4})\s*年)?\s*(闰)?\s*(十一|十二|正|冬|腊|[一二三四五六七八九十]|\d{1,2})\s*月\s*"
    r"(初[一二三四五六七八九十]|二十[一二三四五六七八九]?|三十|十[一二三四五六七八九]?|廿[一二三四五六七八九]?|卅|\d{1,2})\s*[日号]?")
_CN_DIGIT = {c: i + 1 for i, c in enumerate("一二三四五六七八九十")}


def _lunar_month_num(s: str) -> int:
    if s.isdigit():
        return int(s)
    return {"正": 1, "冬": 11, "腊": 12, "十一": 11, "十二": 12}.get(s) or _CN_DIGIT.get(s, 0)


def _lunar_day_num(s: str) -> int:
    if s.isdigit():
        return int(s)
    if s.startswith("初"):
        return _CN_DIGIT.get(s[1:], 0)
    if s in ("三十", "卅"):
        return 30
    if s.startswith("二十"):          # v5.17.2.4 二十一～二十九（以前只认「二十」，腊月二十三读成二十）
        return 20 + (_CN_DIGIT.get(s[2:], 0) if len(s) > 2 else 0)
    if s.startswith("十"):
        return 10 + (_CN_DIGIT.get(s[1:], 0) if len(s) > 1 else 0)
    if s.startswith("廿"):
        return 20 + (_CN_DIGIT.get(s[1:], 0) if len(s) > 1 else 0)
    return 0


def parse_lunar(text: str) -> Optional[Tuple[int, int, int, bool]]:
    """「农历三月初八」「阴历1998年八月十五」「农历腊月廿三」「农历闰六月初二」→ (年 或 0, 月, 日, 闰)。"""
    m = _LUNAR_RE.search(text or "")
    if not m:
        return None
    y = int(m.group(1)) if m.group(1) else 0
    mo, d = _lunar_month_num(m.group(3)), _lunar_day_num(m.group(4))
    if not (1 <= mo <= 12 and 1 <= d <= 30) or (y and not LUNAR_FIRST_YEAR - 40 <= y <= LUNAR_LAST_YEAR):
        return None
    return y, mo, d, bool(m.group(2))


def split_day(text: str) -> Dict[str, Any]:
    """「妈妈生日 农历三月初八」「在一起 2024-05-20」→ {name, y, m, d, cal, leap}；认不出日期时 m=0。"""
    s = (text or "").strip()
    m = _LUNAR_RE.search(s)
    if m:
        lu = parse_lunar(m.group(0))
        name = re.sub(r"\s+", " ", (s[:m.start()] + " " + s[m.end():]).strip(" ，,：:。"))
        if lu:
            return {"name": name, "y": lu[0], "m": lu[1], "d": lu[2], "cal": "农历", "leap": lu[3]}
        return {"name": name, "y": 0, "m": 0, "d": 0, "cal": "农历", "leap": False}
    name, date = split_name_date(s)
    if not date:
        return {"name": name, "y": 0, "m": 0, "d": 0, "cal": "公历", "leap": False}
    return {"name": name, "y": date[0], "m": date[1], "d": date[2], "cal": "公历", "leap": False}


def split_name_date(text: str) -> Tuple[str, Optional[Tuple[int, int, int]]]:
    """「他生日 3月14日」「在一起 2024-05-20」→ (名字, 日期)。"""
    s = (text or "").strip()
    m = _DATE_FULL.search(s) or _DATE_MD.search(s)
    if not m:
        return s, None
    date = parse_date(m.group(0))
    name = (s[:m.start()] + " " + s[m.end():]).strip(" ，,：:。")
    return re.sub(r"\s+", " ", name), date


def guess_kind(name: str) -> str:
    if "生日" in name or "生辰" in name:
        return "生日"
    if re.search(r"纪念|在一起|认识|结婚|领证|恋爱|周年|第一次", name):
        return "纪念日"
    return "其他"


def _occurrence(m: int, d: int, year: int) -> _dt.date:
    """y 年里这个日子（2 月 29 日在平年算 2 月 28 日）。"""
    try:
        return _dt.date(year, m, d)
    except ValueError:
        return _dt.date(year, m, 28)


_NEVER = (10 ** 6, _dt.date.max)


def next_occurrence(e: Dict[str, Any], today: _dt.date) -> Tuple[int, _dt.date]:
    """离下一次还有几天（今天就是 → 0）。农历的按农历算（闰月出生的按平月过；这个月没有三十就过廿九）。"""
    if e.get("cal") == "农历":
        lu = solar_to_lunar(today)
        if lu is None:
            return _NEVER
        for ly in (lu[0] - 1, lu[0], lu[0] + 1):
            occ = lunar_to_solar(ly, int(e["m"]), int(e["d"]), bool(e.get("leap")))
            if occ is not None and occ >= today:
                return (occ - today).days, occ
        return _NEVER
    occ = _occurrence(int(e["m"]), int(e["d"]), today.year)
    if occ < today:
        occ = _occurrence(int(e["m"]), int(e["d"]), today.year + 1)
    return (occ - today).days, occ


def day_label(e: Dict[str, Any]) -> str:
    """列表里显示的日期：1998-3-14 · 农历三月初八。"""
    if e.get("cal") == "农历":
        return "农历" + (f"{e['y']}年" if e.get("y") else "") + lunar_name(int(e["m"]), int(e["d"]), bool(e.get("leap")))
    return (f"{e['y']}-" if e.get("y") else "") + f"{e['m']}-{e['d']}"


class Days:
    """一个人的生日 / 纪念日。JSON：{"next": 3, "items": [{"id", "name", "kind", "y", "m", "d", "added"}]}"""

    MAX = 50

    def __init__(self, raw: str = ""):
        try:
            d = json.loads(raw or "{}")
        except (ValueError, TypeError):
            d = {}
        d = d if isinstance(d, dict) else {}
        self.items: List[Dict[str, Any]] = [x for x in (d.get("items") or []) if isinstance(x, dict) and x.get("m")]
        self.next = int(d.get("next") or (max([int(x.get("id") or 0) for x in self.items] or [0]) + 1))

    def dump(self) -> str:
        return json.dumps({"next": self.next, "items": self.items}, ensure_ascii=False)

    def add(self, name: str, date: Tuple[int, int, int], kind: str = "", now: Optional[float] = None,
            cal: str = "公历", leap: bool = False) -> Optional[int]:
        name = (name or "").strip()[:30]
        if not name or not date:
            return None
        y, m, d = date
        cal = "农历" if cal == "农历" else "公历"
        for x in self.items:            # 同名同日子：不重复记
            if x["name"] == name and (x["m"], x["d"]) == (m, d) and x.get("cal", "公历") == cal:
                if y and not x.get("y"):
                    x["y"] = y
                return int(x["id"])
        if len(self.items) >= self.MAX:
            return None
        i = self.next
        self.next += 1
        e = {"id": i, "name": name, "kind": kind if kind in KINDS else guess_kind(name),
             "y": int(y or 0), "m": int(m), "d": int(d), "added": now or time.time()}
        if cal == "农历":
            e["cal"], e["leap"] = "农历", bool(leap)
        self.items.append(e)
        return i

    def remove(self, i: int) -> bool:
        n = len(self.items)
        self.items = [x for x in self.items if int(x["id"]) != int(i)]
        return len(self.items) != n

    def upcoming(self, today: _dt.date, within: int = 30) -> List[Tuple[int, _dt.date, Dict[str, Any]]]:
        out = []
        for e in self.items:
            k, occ = next_occurrence(e, today)
            if k <= within:
                out.append((k, occ, e))
        out.sort(key=lambda r: r[0])
        return out


def _nth(e: Dict[str, Any], occ: _dt.date) -> int:
    if not e.get("y"):
        return 0
    if e.get("cal") == "农历":
        lu = solar_to_lunar(occ)
        return (lu[0] - int(e["y"])) if lu else 0
    return occ.year - int(e["y"])


def describe(e: Dict[str, Any], k: int, occ: _dt.date, you: str = "他") -> str:
    """一个日子在注入里怎么说。k = 还有几天。"""
    name = e["name"]
    n = _nth(e, occ)
    extra = ""
    if n > 0 and e.get("kind") == "生日" and n < 120:
        extra = f"（{n}岁）"
    elif n > 0:
        # 「在一起」「认识」「结婚」这种 → 「我们在一起2周年」；别的 → 「领证纪念日（2周年）」
        if re.match(r"^(我们)?(在一起|认识|结婚|领证|恋爱|相遇|第一次)", name):
            name = name.replace("纪念日", "")
            name = name if name.startswith("我们") else "我们" + name
            name, extra = f"{name}{n}周年", ""
        else:
            extra = f"（{n}周年）"
    lun = (f"（农历{lunar_name(int(e['m']), int(e['d']), bool(e.get('leap')))}）"
           if e.get("cal") == "农历" and not extra else "")
    if k == 0:
        return f"今天是{name}{extra}{lun}！记得好好说一声。"
    when = "明天" if k == 1 else "后天" if k == 2 else f"{k}天后（{occ.month}月{occ.day}日）"
    return f"{when}是{name}{extra}{lun}。"


def met_line(met_ts: float, now: Optional[float] = None, you: str = "他") -> str:
    """认识第 100 天、1 周年……当天提一句；不是这种日子返回空串。"""
    if not met_ts or met_ts <= 0:
        return ""
    now = now if now is not None else time.time()
    t0 = time.localtime(met_ts)
    t1 = time.localtime(now)
    d0 = _dt.date(t0.tm_year, t0.tm_mon, t0.tm_mday)
    d1 = _dt.date(t1.tm_year, t1.tm_mon, t1.tm_mday)
    n = (d1 - d0).days + 1             # 认识那天算第 1 天
    if n <= 1:
        return ""
    years = d1.year - d0.year
    import calendar as _cal
    if d0.month == 2 and d0.day == 29:
        target = (2, 29) if _cal.isleap(d1.year) else (2, 28)     # v5.17.2.4 闰年就在 2 月 29 日过
    else:
        target = (d0.month, d0.day)
    if years >= 1 and (d1.month, d1.day) == target:
        return f"今天是我和{you}认识{years}周年。"
    if n in MILESTONE_DAYS:
        return f"今天是我和{you}认识的第{n}天。"
    return ""


def day_items(days: Optional["Days"], met_ts: float, now: Optional[float] = None, you: str = "他",
              ahead: int = 3) -> List[Tuple[int, str]]:
    """注入用：(还有几天, 一句话)。今天的排最前，ahead 天以内的跟着。"""
    now = now if now is not None else time.time()
    t = time.localtime(now)
    today = _dt.date(t.tm_year, t.tm_mon, t.tm_mday)
    out: List[Tuple[int, str]] = []
    if days is not None:
        for k, occ, e in days.upcoming(today, ahead):
            out.append((k, describe(e, k, occ, you)))
    ml = met_line(met_ts, now, you)
    if ml:
        out.append((0, ml))
    out.sort(key=lambda r: r[0])
    return out


def today_refs(days: Optional["Days"], met_ts: float, now: Optional[float] = None, you: str = "他"
               ) -> List[Tuple[str, str]]:
    """主动找人用：今天正好是的日子 [(ref, 说法)]。ref 带日期，一年只算一次。"""
    now = now if now is not None else time.time()
    t = time.localtime(now)
    today = _dt.date(t.tm_year, t.tm_mon, t.tm_mday)
    tag = today.strftime("%Y%m%d")
    out = []
    if days is not None:
        for k, occ, e in days.upcoming(today, 0):
            out.append((f"d{e['id']}_{tag}", describe(e, 0, occ, you).replace("记得好好说一声。", "")
                        .rstrip("！").replace("今天是", "", 1)))
    ml = met_line(met_ts, now, you)
    if ml:
        out.append((f"m_{tag}", ml.rstrip("。").replace("今天是", "", 1)))
    return out
