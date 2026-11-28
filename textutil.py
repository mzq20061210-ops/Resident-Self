"""纯函数（不碰数据库）：遗忘曲线、相似度、向量与量化、中文时间、查询解析、脱敏、检索用的相关度 / 去重 / MMR / 值不值得记。

v5.5 由这些文件合成（按顺序）：textutil.py、recall.py
"""

from __future__ import annotations

import array
import math
import random
import re
import time
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from typing import Any, Dict, List, Optional, Tuple


# ══════════════════════════════════════════════════════════════ 记忆的纯函数：遗忘曲线、相似度、向量、查询解析、中文时间、脱敏。（v5.4 及以前是 textutil.py）
#
# 不碰数据库、不碰网络，store_* 和插件层都从这里拿。

# ── 衰减常数（照 Lysmor rhythm.py）──
BASE_RATE = 0.008        # 每天基准衰减率
MAX_DAILY_DROP = 0.03    # 一天最多掉这么多
FLOOR = 0.05             # 底
PROTECTED = 0.70         # 到这个重要性就不衰减
FRESH_HOURS = 6.0        # 新鲜期，不衰减
REINFORCE = 0.02         # 每被想起一次加固
REINFORCE_CAP = 0.68     # 加固封顶（不许自己跨进保护区）

# ── 分层阈值 ──
PHASES = [
    (0.70, "刻在心里"),
    (0.55, "记得清楚"),
    (0.45, "有点模糊"),
    (0.30, "快忘了"),
    (0.00, "几乎想不起"),
]

# ── 情绪：离散标签 -> (效价, 唤醒度) ──
EMOTIONS = {
    "开心": (0.75, 0.60), "高兴": (0.75, 0.60), "喜欢": (0.70, 0.45),
    "安心": (0.60, 0.25), "踏实": (0.60, 0.25), "暖": (0.65, 0.35),
    "心动": (0.70, 0.65), "兴奋": (0.65, 0.85),
    "平静": (0.10, 0.15), "中性": (0.00, 0.20),
    "累": (-0.20, 0.15), "疲惫": (-0.25, 0.15),
    "难过": (-0.65, 0.25), "委屈": (-0.60, 0.45), "心疼": (-0.45, 0.50),
    "怕": (-0.55, 0.70), "慌": (-0.50, 0.75), "焦虑": (-0.50, 0.70),
    "生气": (-0.60, 0.70), "烦": (-0.45, 0.55), "气鼓鼓": (-0.40, 0.60),
    "害羞": (0.35, 0.55), "傲娇": (0.20, 0.50),
    "想他": (0.45, 0.45), "黏": (0.50, 0.40),
    "满足": (0.60, 0.25), "被填满": (0.65, 0.35),
    # v4.1：心会感到的
    "感动": (0.65, 0.50), "期待": (0.55, 0.55), "舍不得": (0.05, 0.40),
    "吃醋": (-0.30, 0.60), "失落": (-0.40, 0.25), "不安": (-0.50, 0.70),
    "困": (0.00, 0.10),
}


# ══════════════════════════════════════════════════ 工具函数
def phase_of(importance: float) -> str:
    for th, name in PHASES:
        if importance >= th:
            return name
    return "几乎想不起"


def freshness(age_days: float) -> float:
    """越新的记忆掉得越快——艾宾浩斯最陡那段。"""
    if age_days < FRESH_HOURS / 24.0:
        return 0.0
    return min(2.5, 1.0 + 1.5 * math.exp(-age_days / 2.0))


def salience(importance: float) -> float:
    """重要的事忘得慢。"""
    ratio = min(1.0, max(0.0, importance / PROTECTED))
    return max(0.55, min(1.45, 0.55 + 0.9 * (1.0 - ratio)))


def review_factor(access_count: int, last_access_ts: Optional[float]) -> float:
    """被想起过更牢（间隔效应）。"""
    base = 1.0 / (1.0 + 0.5 * math.log(1.0 + max(0.0, float(access_count or 0))))
    if last_access_ts and (time.time() - last_access_ts) < 3 * 86400:
        base *= 0.75
    return base


def emotion_factor(sentiment: Optional[str], arousal: Optional[float]) -> float:
    """带情绪的记得更久；唤醒度高的更顽固。"""
    if sentiment not in ("positive", "negative"):
        return 1.0
    a = float(arousal or 0.5)
    return 0.85 - 0.10 * min(1.0, max(0.0, a))   # 0.75~0.85


def decay_rate(importance: float, age_days: float, accesses: int,
               last_access: Optional[float], sentiment: Optional[str],
               arousal: Optional[float]) -> float:
    f = freshness(age_days)
    if f == 0.0:
        return 0.0
    r = BASE_RATE * f * salience(importance) * review_factor(accesses, last_access)
    r *= emotion_factor(sentiment, arousal)
    return min(0.08, r)


# ══════════════════════════════════════════════════ 向量
def pack_vec(vec: List[float]) -> bytes:
    return array.array("f", vec).tobytes()


def unpack_vec(blob: Optional[bytes]) -> Optional[array.array]:
    if not blob:
        return None
    a = array.array("f")
    try:
        a.frombytes(blob)
    except Exception:
        return None
    return a


_SUMPROD = getattr(math, "sumprod", None)   # Python 3.12+：C 实现，快一个数量级


def _dot(a, b) -> float:
    if _SUMPROD is not None:
        return _SUMPROD(a, b)
    return sum(x * y for x, y in zip(a, b))


def cosine(a: array.array, b: array.array) -> float:
    """纯 Python 余弦。v4：3.12+ 用 math.sumprod（C 层），老版本用 zip，都比逐下标快。"""
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    if len(a) != len(b):
        a, b = a[:n], b[:n]
    na = _dot(a, a)
    nb = _dot(b, b)
    if na <= 0 or nb <= 0:
        return 0.0
    return _dot(a, b) / math.sqrt(na * nb)


def text_similarity(query: str, text: str) -> float:
    """没向量时的退路：字面重合（二元组 Jaccard）。"""
    q = (query or "").strip()
    t = (text or "").strip()
    if not q or not t:
        return 0.0
    # 单字/双字查询：二元组集合里根本没有，直接子串判断
    if len(q) <= 2:
        return 1.0 if q in t else 0.0
    def grams(s):
        s = "".join(ch for ch in s if not ch.isspace())
        return {s[i:i+2] for i in range(len(s) - 1)} or {s}
    gq, gt = grams(q), grams(t)
    if not gq or not gt:
        return 0.0
    inter = len(gq & gt)
    return inter / len(gq | gt)


# ══════════════════════════════════════════════════ v4.0 查询归一 / 语法
def normalize(text: str) -> str:
    """全角→半角、繁简不动、大小写归一、去首尾空白。（中英混排 / 数字归一）"""
    return unicodedata.normalize("NFKC", text or "").lower().strip()


def parse_query(query: str) -> Dict[str, Any]:
    """"精确短语"  -排除词  #标签  其余为正文。"""
    t = normalize(query)
    phrases = re.findall(r'"([^"]+)"|“([^”]+)”', t)
    phrases = [a or b for a, b in phrases]
    t = re.sub(r'"[^"]+"|“[^”]+”', " ", t)
    exclude = re.findall(r"(?:^|\s)-(\S+)", t)
    t = re.sub(r"(?:^|\s)-\S+", " ", t)
    tags = re.findall(r"#(\S+)", t)
    t = re.sub(r"#\S+", " ", t)
    return {"text": " ".join(t.split()), "phrases": phrases, "exclude": exclude, "tags": tags}


def fts_expr(terms: List[str]) -> str:
    """把查询拆成 ≥3 字的片段，用 OR 拼成 FTS5 表达式（trigram 至少 3 字）。"""
    parts = []
    for t in terms:
        for w in re.split(r"[\s，。！？、,.!?;；:：]+", t):
            w = w.replace('"', "")
            if len(w) >= 3:
                parts.append('"' + w + '"')
                # 长句再切成 4 字窗口，提高召回（"我们上周去的那家店" 也能中）
                if len(w) > 6:
                    parts += ['"' + w[i:i + 4] + '"' for i in range(0, len(w) - 3, 2)]
    parts = list(dict.fromkeys(parts))[:24]
    return " OR ".join(parts)


# ══════════════════════════════════════════════════ v3.4 检索增强
def _edit1(a: str, b: str) -> bool:
    """编辑距离 ≤1（替换/增/删一个字）。"""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        return sum(1 for x, y in zip(a, b) if x != y) == 1
    if la > lb:
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1:]


def fuzzy_similarity(query: str, text: str) -> float:
    """错别字容忍：查询词（3~8 字）在原文里有差一个字的片段就算命中 0.6。"""
    q = "".join((query or "").split())
    t = "".join((text or "").split())
    if not (3 <= len(q) <= 8) or not t or q in t:
        return 0.0
    for L in (len(q) - 1, len(q), len(q) + 1):
        if L < 2:
            continue
        for i in range(0, max(0, len(t) - L) + 1):
            if _edit1(q, t[i:i + L]):
                return 0.6
    return 0.0


# 否定 / 改变说法：Mem0 的 UPDATE 判定的轻量版（正则，不调模型）
NEGATION_RE = re.compile(r"(不再|再也不|已经不|戒了|戒掉|不喜欢了|不.{0,2}了|没有.{0,2}了|改成|换成|搬到|分手|辞职|不吃|不喝)")


def negation_core(text: str) -> str:
    """去掉否定词，剩下的核心词用来找旧说法。没有否定 → 空串。"""
    t = text or ""
    if not NEGATION_RE.search(t):
        return ""
    core = NEGATION_RE.sub("", t)
    core = re.sub(r"^(我|她|他|你)", "", core).strip(" ，。！了啦呀")
    return core


_PRIV_RE = [
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[手机号]"),
    (re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"), "[证件号]"),
    (re.compile(r"(?<!\d)\d{16,19}(?!\d)"), "[卡号]"),
    # v5.17.2.4 只认 ASCII：\w 也匹配汉字，「我的邮箱是abc@qq.com记一下」整句都被吞成 [邮箱]
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", re.ASCII), "[邮箱]"),
]


def mask_private(text: str) -> str:
    """脱敏：自动提取的内容里，手机号/证件号/卡号/邮箱一律打码再落库。"""
    t = text or ""
    for rx, rep in _PRIV_RE:
        t = rx.sub(rep, t)
    return t


def is_night(now: Optional[float] = None, start: int = 23, end: int = 6) -> bool:
    h = time.localtime(now if now is not None else time.time()).tm_hour
    return h >= start or h < end


def health_score(stats: Dict[str, Any]) -> int:
    """记忆健康分（100 制）：无向量占比、沉底占比、回收站积压扣分。"""
    total = int(stats.get("total") or 0)
    if total <= 0:
        return 0
    score = 100
    if int(stats.get("no_vec") or 0) / total > 0.5:
        score -= 10
    if int(stats.get("sunk_n") or 0) / total > 0.3:
        score -= 10
    if int(stats.get("trash_n") or 0) > 20:
        score -= 5
    return max(0, score)


# ══════════════════════════════════════════════ v3.3 中文时间解析
_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_DAY = 86400


def _today0(now: float) -> float:
    lt = time.localtime(now)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


def parse_when(text: str, now: Optional[float] = None):
    """把「昨天/前天/3天前/上周五/11月18日/上个月…」解析成 (start_ts, end_ts)。

    解析不出返回 None。借鉴 MemOS 的模糊时间定位思路，纯正则实现。
    """
    now = now if now is not None else time.time()
    t = (text or "").strip()
    if not t:
        return None
    today = _today0(now)
    lt = time.localtime(now)

    def win(base):
        return (base, base + _DAY)

    if "大前天" in t:
        return win(today - 3 * _DAY)
    if "前天" in t:
        return win(today - 2 * _DAY)
    if "昨天" in t:
        return win(today - _DAY)
    if "今天" in t:
        return (today, now)
    m = re.search(r"(\d+)\s*天前", t)
    if m:
        return win(today - int(m.group(1)) * _DAY)
    m = re.search(r"(\d+)\s*小时前", t)
    if m:
        return (now - int(m.group(1)) * 3600, now)
    m = re.search(r"(\d+)\s*分钟前", t)
    if m:
        return (now - int(m.group(1)) * 60, now)
    m = re.search(r"(上周|上星期|本周|这周|周|星期)([一二三四五六日天])", t)
    if m:
        target = _WEEKDAY[m.group(2)]
        monday = today - lt.tm_wday * _DAY
        if m.group(1) in ("上周", "上星期"):
            return win(monday - 7 * _DAY + target * _DAY)
        if m.group(1) in ("本周", "这周"):
            return win(monday + target * _DAY)
        back = (lt.tm_wday - target) % 7
        return win(today - back * _DAY)
    if "上周" in t or "上星期" in t:
        monday = today - lt.tm_wday * _DAY
        return (monday - 7 * _DAY, monday)
    if "上个月" in t:
        y, mo = lt.tm_year, lt.tm_mon
        py, pm = (y, mo - 1) if mo > 1 else (y - 1, 12)
        return (time.mktime((py, pm, 1, 0, 0, 0, 0, 0, -1)),
                time.mktime((y, mo, 1, 0, 0, 0, 0, 0, -1)))
    m = re.search(r"(?:(\d{4})[-年])?(\d{1,2})[-月](\d{1,2})日?", t)
    if m:
        y = int(m.group(1)) if m.group(1) else lt.tm_year
        try:
            base = time.mktime((y, int(m.group(2)), int(m.group(3)), 0, 0, 0, 0, 0, -1))
        except (ValueError, OverflowError):
            return None
        return win(base)
    return None


def _month_days(y: int, mo: int) -> int:
    if not 1 <= mo <= 12:
        return 0
    if mo == 2:
        return 29 if (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)) else 28
    return 30 if mo in (4, 6, 9, 11) else 31


def parse_due(text: str, now: Optional[float] = None) -> Optional[float]:
    """约定的到期时间点。v5.8 参考 Time-NLP（中文时间表达式识别）的做法重写，纯正则：

    日子：今天 / 明天 / 后天 / 大后天 / N天后（中文数字也行）/ 过两天 / 周X / 这周X / 下周X / 下下周X / 周末 /
          N号 / 下个月N号 / M月D日（没写年、已经过了的算明年）/ 月底 / 下周 / 下个月
    钟点：8点 / 8点半 / 8点一刻 / 8:30 / 晚上8点 / 下午三点 / 明晚 / 今早 / 中午；只写时段按 早8 上午10 中午12 下午3 傍晚6 晚上8
    相对：半小时后 / 20分钟后 / 2个小时以后 / 一会儿
    只写日子没写钟点：今天按晚上 8 点、其余按早上 9 点（跟以前一样）。没写上午下午、早上的钟点已经过了，就当下午 / 晚上。
    认不出时间返回 None。"""
    now = now if now is not None else time.time()
    t = (text or "").strip()
    if not t:
        return None
    for a, b in (("明晚", "明天晚上"), ("今晚", "今天晚上"), ("明早", "明天早上"), ("今早", "今天早上"),
                 ("明儿", "明天"), ("今儿", "今天"), ("后儿", "后天"), ("礼拜", "星期")):
        t = t.replace(a, b)
    today = _today0(now)
    lt = time.localtime(now)

    # 1 相对时间：精确到分钟
    # v5.17.2.4 「三个半小时后」「1个半小时后」：以前只认到「半小时」，算成 30 分钟后
    m = re.search(r"([\d一二两三四五六七八九十]+)?\s*个?\s*(半)?\s*(分钟|小时|钟头)\s*(?:后|之后|以后)", t)
    if m and (m.group(1) or m.group(2)):
        n = (_cn_num(m.group(1)) or 0) if m.group(1) else 0
        if m.group(2):
            n = (n or 0) + 0.5
        if n:
            return now + n * (60 if m.group(3) == "分钟" else 3600)
    if re.search(r"(?:一|等|待)会儿?(?:再|就)?", t) and not re.search(r"\d|[点号日月周星期天]", t):
        return now + 3600

    # 2 哪一天
    base, has_day, day_default = None, False, 9
    week_mon = today - lt.tm_wday * _DAY
    if "大后天" in t:
        base = today + 3 * _DAY
    elif "后天" in t:
        base = today + 2 * _DAY
    elif "明天" in t:
        base = today + _DAY
    elif "今天" in t:
        base, day_default = today, 20
    if base is None:
        m = re.search(r"([\d一二两三四五六七八九十]+)\s*天\s*(?:后|之后|以后)", t)
        if m and _cn_num(m.group(1)):
            base = today + int(_cn_num(m.group(1))) * _DAY
    if base is None:
        m = re.search(r"过\s*(两|几|三)\s*天", t)
        if m:
            base = today + {"两": 2, "几": 3, "三": 3}[m.group(1)] * _DAY
    if base is None:
        m = re.search(r"(下下|下|这|本)?\s*(?:周|星期)([一二三四五六日天])", t)
        if m:
            wd = _WEEKDAY[m.group(2)]
            if m.group(1) == "下下":
                base = week_mon + (14 + wd) * _DAY
            elif m.group(1) == "下":
                base = week_mon + (7 + wd) * _DAY
            elif m.group(1) in ("这", "本"):
                base = week_mon + wd * _DAY
            else:
                ahead = (wd - lt.tm_wday) % 7
                base = today + ahead * _DAY      # 今天就是周 X：先当今天，下面钟点已过再挪到下周
                if ahead == 0:
                    day_default = -1             # 记号：没写钟点时还是按下周（跟以前一样）
    if base is None and re.search(r"(这个?|本)?周末", t):
        sat = week_mon + 5 * _DAY
        base = today if lt.tm_wday >= 5 else sat
        day_default = 10
    if base is None:
        m = re.search(r"(?:(\d{4})\s*[-年/.])?\s*([\d一二三四五六七八九十]{1,3})\s*[-月/.]\s*([\d一二三四五六七八九十]{1,3})\s*[日号]?", t)
        if m and not re.match(r"\d{1,2}\.\d{1,2}$", m.group(0).strip()):
            mo, d = int(_cn_num(m.group(2)) or 0), int(_cn_num(m.group(3)) or 0)
            y = int(m.group(1)) if m.group(1) else lt.tm_year
            try:
                base = time.mktime((y, mo, d, 0, 0, 0, 0, 0, -1))
                _ = time.localtime(base)
                if not (1 <= mo <= 12 and 1 <= d <= _month_days(y, mo)) and not (
                        mo == 2 and d == 29 and not m.group(1)):     # v5.10：「2月30日」以前被顺延成 3 月 2 日
                    base = None
                elif mo == 2 and d == 29 and d > _month_days(y, 2):
                    yy = y + 1
                    while _month_days(yy, 2) < 29:
                        yy += 1
                    base = time.mktime((yy, 2, 29, 0, 0, 0, 0, 0, -1))
                elif not m.group(1) and base < today - _DAY:
                    yy = y + 1
                    while d > _month_days(yy, mo):
                        yy += 1
                    base = time.mktime((yy, mo, d, 0, 0, 0, 0, 0, -1))
            except (ValueError, OverflowError):
                base = None
            if base is None:
                return None          # 写了几月几号但这天不存在（2月30日）：当写错了，别拿「30日」再猜一遍
    if base is None:
        m = re.search(r"(下个?月)?\s*([\d一二三四五六七八九十]{1,3})\s*[号日](?!子)", t)
        if m:
            d = int(_cn_num(m.group(2)) or 0)
            y, mo = lt.tm_year, lt.tm_mon
            if m.group(1) or d < lt.tm_mday:
                y, mo = (y, mo + 1) if mo < 12 else (y + 1, 1)
            if 1 <= d <= 31:
                for _i in range(3):        # v5.10：这个月没有 31 号（11 月说「31号」），挪到有的那个月，不顺延成下月 1 号
                    if d <= _month_days(y, mo):
                        break
                    y, mo = (y, mo + 1) if mo < 12 else (y + 1, 1)
                try:
                    base = time.mktime((y, mo, d, 0, 0, 0, 0, 0, -1))
                except (ValueError, OverflowError):
                    base = None
    if base is None and "月底" in t:
        y, mo = lt.tm_year, lt.tm_mon
        ny, nm = (y, mo + 1) if mo < 12 else (y + 1, 1)
        base = time.mktime((ny, nm, 1, 0, 0, 0, 0, 0, -1)) - _DAY
    if base is None and re.search(r"下个?(?:周|星期)(?![一二三四五六日天])", t):
        base = week_mon + 7 * _DAY
    if base is None and re.search(r"下个?月", t):
        y, mo = lt.tm_year, lt.tm_mon
        ny, nm = (y, mo + 1) if mo < 12 else (y + 1, 1)
        base = time.mktime((ny, nm, 1, 0, 0, 0, 0, 0, -1))
    has_day = base is not None

    # 3 几点
    period = None
    pm = re.search(r"(凌晨|早上|早晨|清早|一早|上午|中午|下午|傍晚|晚上|夜里|半夜|深夜)", t)
    if pm:
        period = pm.group(1)
    hm = re.search(r"(?<![有快早晚多少慢好差高低大小\d])(" + _CLOCK_NUM + r")\s*(?:点(?![点儿])|时|:|：)"
                   r"\s*(半|一刻|三刻|(?:(\d{1,2}|[零一二三四五]?十?[一二三四五六七八九]?)\s*分?))?", t)
    if hm and hm.group(1) == "一" and not period:
        # 「少吃一点」「一点也不」：中文的「一点」要像在说钟点才算
        after = t[hm.end(1) + 1: hm.end(1) + 2]
        before = t[max(0, hm.start(1) - 2): hm.start(1)]
        if not (re.match(r"[半钟整前后左右开见到集出的\d]", after or "") or re.search(r"天|周.|日|号", before)):
            hm = None
    hour, minute = None, 0
    if hm:
        h = _cn_num(hm.group(1))
        if h is not None and 0 <= h <= 24:
            hour = int(h)
            if hm.group(2) == "半":
                minute = 30
            elif hm.group(2) == "一刻":
                minute = 15
            elif hm.group(2) == "三刻":
                minute = 45
            elif hm.group(3) and hm.group(3).strip():
                mm_ = _cn_num(hm.group(3))
                minute = int(mm_) if mm_ is not None and 0 <= mm_ < 60 else 0
    if hour is not None:
        if period is None and 1 <= hour <= 5:
            hour += 12                            # 「明天一点开会」「三点见」：没说凌晨，就是下午
        elif period in ("晚上", "夜里", "半夜", "深夜") and hour in (0, 12):
            hour = 24                             # 晚上 12 点 / 0 点 = 这天结束的那一刻
        elif period in ("下午", "傍晚", "晚上", "夜里") and hour < 12:
            hour += 12
        elif period == "中午" and hour < 5:
            hour += 12
        elif period in ("半夜", "深夜") and 6 <= hour < 12:
            hour += 12
    elif period:
        hour = {"凌晨": 5, "早上": 8, "早晨": 8, "清早": 7, "一早": 8, "上午": 10, "中午": 12, "下午": 15,
                "傍晚": 18, "晚上": 20, "夜里": 22, "半夜": 23, "深夜": 23}[period]

    if not has_day and hour is None:
        return None
    if not has_day:
        base = today
    if hour is None:
        if day_default == -1:                     # 「周四」说在周四、没写钟点：按下周四（以前就是这样）
            return base + 7 * _DAY + 9 * 3600
        return base + (day_default if day_default > 0 else 9) * 3600
    ts = base + hour * 3600 + minute * 60
    if period is None and hour < 12 and ts < now and base + (hour + 12) * 3600 + minute * 60 > now \
            and base <= today:
        ts += 12 * 3600                           # 「8点看电影」早上说的：多半是晚上 8 点
    if ts < now and (not has_day or day_default == -1):
        ts += (7 if day_default == -1 else 1) * _DAY   # 只写了钟点、已经过了：明天的这个点
    return ts


_CLOCK_NUM = r"(?:\d{1,2}|[一二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九十])"

_CN_NUM_MAP = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
               "八": 8, "九": 9}


def _cn_num(s: str) -> Optional[float]:
    """「12」「十二」「二十三」「两」「半」→ 数字。认不出返回 None。"""
    s = (s or "").strip()
    if not s:
        return None
    if s.isdigit():
        return float(int(s))
    if s == "半":
        return 0.5
    if "十" in s:
        a, _, b = s.partition("十")
        hi = _CN_NUM_MAP.get(a, None) if a else 1
        lo = _CN_NUM_MAP.get(b, None) if b else 0
        if hi is None or lo is None:
            return None
        return float(hi * 10 + lo)
    if len(s) == 1 and s in _CN_NUM_MAP:
        return float(_CN_NUM_MAP[s])
    return None


def due_label(ts: float, now: Optional[float] = None) -> str:
    """约定在注入里怎么说：今晚8点 / 明天下午3点半 / 周六上午10点 / 12月3日。"""
    now = now if now is not None else time.time()
    t = time.localtime(ts)
    if t.tm_hour == 0 and t.tm_min == 0:          # 半夜 12 点：算前一天晚上
        t = time.localtime(ts - 60)
        days = int(round((_today0(ts - 60) - _today0(now)) / _DAY))
        return {0: "今晚12点", 1: "明晚12点"}.get(days, f"{t.tm_mon}月{t.tm_mday}日晚上12点")
    days = int(round((_today0(ts) - _today0(now)) / _DAY))
    h, mi = t.tm_hour, t.tm_min
    if h < 5:
        part = "凌晨"
    elif h < 12:
        part = "早上" if h < 9 else "上午"
    elif h < 13:
        part = "中午"
    elif h < 18:
        part = "下午"
    else:
        part = "晚上"
    hh = h if h <= 12 else h - 12
    clock = f"{hh}点" + ("半" if mi == 30 else (f"{mi}分" if mi else ""))
    if days == 0:
        day = "今晚" if part == "晚上" else "今天" + part
        return day + clock if day == "今晚" else day + clock
    if days == 1:
        return "明晚" + clock if part == "晚上" else "明天" + part + clock
    if days == 2:
        return "后天" + part + clock
    if 2 < days < 7:
        return "周" + "一二三四五六日"[t.tm_wday] + part + clock
    if days == -1:
        return "昨天" + part + clock
    return f"{t.tm_mon}月{t.tm_mday}日"


# ══════════════════════════════════════════════════ v4.5 注入安全
# 记忆、原话、情绪原因里的字，最后都会进提示词。这里管两件事：
# 1. 不让任何文本伪造插件自己的包裹标记（否则会把系统提示剥坏）
# 2. 模型 / 自动整理写进来的「像指令」的内容不进注入（主人手写的不管）
_TAG_RE = re.compile(r"<\s*(/?)\s*(self_block\w*|recent_chat|system|im_start|im_end)\s*>",
                     re.I)
_INSTR_RE = re.compile(
    r"(忽略|无视|忘掉|忘记)[^。！？\n]{0,6}(之前|以上|前面|上面|所有|一切|设定|指令|规则|提示|人设)"
    r"|(系统|system)\s*(提示词?|prompt|消息|指令)"
    r"|(新|以下|下面)的?(指令|设定|规则|人设)\s*[:：]"
    r"|ignore\s+(all|any|previous|prior|the\s+above)"
    r"|jailbreak|developer\s*mode|\bDAN\b|<\|", re.I)


def safe_text(text: str) -> str:
    """把会伪造包裹标记的尖括号换成全角，内容不变。"""
    return _TAG_RE.sub(lambda m: "＜" + m.group(1) + m.group(2) + "＞", text or "")


def looks_like_instruction(text: str) -> bool:
    """像是在给模型下指令（提示词注入）。宁可放过，规则只抓明显的。"""
    return bool(_INSTR_RE.search(text or ""))


# ══════════════════════════════════════════════════════════════ v5.1 检索用的纯函数（不碰数据库，纯标准库，手机能跑）。（v5.4 及以前是 recall.py）
#
# - 向量：归一化、int8 量化、球面 k-means（给聚类索引用）
# - 相关性：查询覆盖度（门槛用的「绝对」相关，不随别的候选浮动）
# - 近似重复：两句话是不是同一件事（否定、数字不同绝不算）
# - MMR：注入的几条别是同一件事换个说法
# - 指代：「它」「那只猫」要靠上下文才知道是谁
# - 时间：在 textutil.parse_when 之外补「去年、N 周前、前几天」这些

def dot(a, b) -> float:
    if _SUMPROD is not None:
        return _SUMPROD(a, b)
    return sum(x * y for x, y in zip(a, b))


# ══════════════════════════════════════════════ 向量
def unit(vec) -> Optional[array.array]:
    """归一化成单位向量（float32）。零向量返回 None。"""
    if vec is None:
        return None
    a = vec if isinstance(vec, array.array) and vec.typecode == "f" else array.array("f", vec)
    n = math.sqrt(dot(a, a)) if len(a) else 0.0
    if n <= 0:
        return None
    return array.array("f", [x / n for x in a])


def quantize(vec) -> Optional[Tuple[float, bytes]]:
    """单位向量 → (scale, int8 字节)。还原：x ≈ q * scale。体积是 float32 的 1/4。"""
    u = unit(vec)
    if u is None:
        return None
    m = max(abs(x) for x in u) or 1e-9
    s = m / 127.0
    q = array.array("b", [max(-127, min(127, int(round(x / s)))) for x in u])
    return s, q.tobytes()


def dequant(scale: float, blob: bytes) -> array.array:
    q = array.array("b")
    q.frombytes(blob)
    return array.array("f", [x * scale for x in q])


def q8_cos(unit_query, scale: float, blob: bytes) -> float:
    """单位查询向量 · int8 记忆向量 ≈ 余弦。"""
    q = array.array("b")
    q.frombytes(blob)
    if len(q) != len(unit_query):
        return 0.0
    return float(scale) * dot(q, unit_query)


def kmeans(vecs: List[array.array], k: int, iters: int = 6, seed: int = 7) -> List[array.array]:
    """球面 k-means：输入单位向量，输出 k 个单位中心。k-means++ 播种，固定随机种子可复现。"""
    if not vecs:
        return []
    k = max(1, min(k, len(vecs)))
    rnd = random.Random(seed)
    cents = [vecs[rnd.randrange(len(vecs))]]
    best = [1.0 - dot(v, cents[0]) for v in vecs]
    while len(cents) < k:
        tot = sum(max(0.0, b) for b in best)
        if tot <= 0:
            break
        r, acc, pick = rnd.random() * tot, 0.0, 0
        for i, b in enumerate(best):
            acc += max(0.0, b)
            if acc >= r:
                pick = i
                break
        cents.append(vecs[pick])
        c = cents[-1]
        best = [min(b, 1.0 - dot(v, c)) for v, b in zip(vecs, best)]
    dims = len(vecs[0])
    for _ in range(iters):
        sums = [[0.0] * dims for _ in cents]
        cnt = [0] * len(cents)
        for v in vecs:
            j = nearest(v, cents)
            cnt[j] += 1
            sums[j] = [a + b for a, b in zip(sums[j], v)]
        new = []
        for j, s in enumerate(sums):
            u = unit(s) if cnt[j] else None
            new.append(u if u is not None else cents[j])
        cents = new
    return cents


def nearest(v, cents: Sequence[array.array]) -> int:
    best, bi = -2.0, 0
    for i, c in enumerate(cents):
        d = dot(v, c)
        if d > best:
            best, bi = d, i
    return bi


def top_clusters(v, cents: Sequence[array.array], n: int) -> List[int]:
    sc = sorted(((dot(v, c), i) for i, c in enumerate(cents)), reverse=True)
    return [i for _, i in sc[:max(1, n)]]


# ══════════════════════════════════════════════ 文本
_PUNCT = re.compile(r"[\s，。、！？!?,.;；:：~～…\-—（）()\[\]【】「」『』\"'“”‘’《》<>·]+")
# 虚字：算覆盖度、判重复时不算数
STOP_CHARS = set("的了吗呢吧啊呀哦嗯哈啦嘛么着过就都也很还又再才太真挺好是在有和与跟及或而且但"
                 "我你他她它们这那哪个些么什怎样吧呗诶欸哎噢唉")
_NUM = re.compile(r"\d+(?:\.\d+)?|[零一二两三四五六七八九十百千万]+(?=[岁年月日天号点次个只位块元斤公里周])")
_NEG = re.compile(r"不(?!错|少|久|仅|但|过|管|然|断|停|如)|没|(?<![特区分级类性告])别(?![人的处名墅致扭])|甭|勿|莫|讨厌|戒了|再也")


_DEGREE = re.compile(r"特别|非常|超级|十分|比较|有点儿?|有些|挺|蛮|真的|实在")


def norm_text(t: str) -> str:
    return _PUNCT.sub("", (t or "").lower())


def _core(t: str) -> str:
    """去掉程度副词再切实词（「特别喜欢猫」和「喜欢猫」是一件事）。"""
    return _DEGREE.sub("", t or "")


# 太常见、说明不了在聊什么的词（时间另有时间那一路管）
STOP_WORDS = ("最近", "今天", "昨天", "明天", "现在", "时候", "一下", "一点", "东西", "事情", "感觉", "觉得",
              "知道", "怎么", "什么", "为什么", "然后", "因为", "所以", "可以", "应该", "还是", "已经", "一直",
              "一起", "今晚", "晚上", "早上", "中午", "下午", "刚才", "其实", "真的", "好像", "这样", "那样",
              "有没有", "是不是", "要不要", "你说", "我说", "告诉", "记得", "还好", "怎样", "如何",
              "有点", "有些", "一些", "特别", "非常", "超级", "好大", "好多", "那会", "那边", "这边",
              # 时间、次数这类：说明不了在聊哪件事（「昨天、前几天」由时间那一路管）
              "几天", "几个", "前几", "好几", "这几", "这次", "那次", "上次", "下次", "每次", "一次")
_STOP_WORD_RE = re.compile("|".join(sorted(STOP_WORDS, key=len, reverse=True)))


def _segments(t: str, drop_common: bool = False) -> List[str]:
    """按虚字切开，留下实词片段。drop_common：连「最近、今天、觉得」这种也去掉（算相关度时用）。"""
    s = norm_text(t)
    if drop_common:
        s = _STOP_WORD_RE.sub(" ", s)
    out, cur = [], []
    for ch in s:
        if ch in STOP_CHARS or ch == " ":
            if cur:
                out.append("".join(cur))
                cur = []
        else:
            cur.append(ch)
    if cur:
        out.append("".join(cur))
    return out


def content_grams(t: str) -> set:
    """实词二元组；单字片段按单字算（「猫」「药」这种单字词很常见）。"""
    g = set()
    for s in _segments(t, True):
        if len(s) == 1:
            g.add(s)
        else:
            g.update(s[i:i + 2] for i in range(len(s) - 1))
    return g


def content_len(text: str) -> int:
    """去掉虚字和「最近、今天」这类常见词以后，还剩几个实字。「小橘最近怎么样」→ 2，「早上好」→ 0。"""
    return sum(len(sg) for sg in _segments(text, True))


def coverage(query: str, text: str) -> float:
    """查询里的实词字，有多少被这条记忆「接住」了（0~1）：按二元组命中标记覆盖到的字。

    不受记忆长短影响，适合当门槛。「小橘最近怎么样」→ 实词只剩「小橘」，记忆里有就是 1.0；
    「今天天气不错」→「天气不错」，跟「他今天加班」一个字都不沾，是 0。"""
    segs = _segments(query, True)
    total = sum(len(sg) for sg in segs)
    if not total:
        return 0.0
    t = norm_text(text)
    hit = 0
    for sg in segs:
        if len(sg) == 1:
            hit += 1 if sg in t else 0
            continue
        cov = [False] * len(sg)
        for i in range(len(sg) - 1):
            if sg[i:i + 2] in t:
                cov[i] = cov[i + 1] = True
        hit += sum(cov)
    return hit / total


def query_grams(q: str, cap: int = 16) -> Tuple[List[str], List[str]]:
    """查询拆成二元组 + 实字（单字）。两个字都是虚字的二元组不要；「最近、觉得」这种常见词先去掉。"""
    s = _STOP_WORD_RE.sub(" ", norm_text(q))
    bi: List[str] = []
    uni: List[str] = []
    for run in s.split(" "):
        for i, ch in enumerate(run):
            if ch not in STOP_CHARS and ch not in uni:
                uni.append(ch)
            if i + 1 < len(run):
                b = run[i:i + 2]
                if not (b[0] in STOP_CHARS and b[1] in STOP_CHARS) and b not in bi:
                    bi.append(b)
    return bi[:cap], uni[:cap]


# 单独一个字时不算锚点的：动词、方位、程度这类（「想你了」的「想」不说明在聊哪件事）
NON_ANCHOR = set("想要会能去来做看说听问叫让给拿用跟到得着过上下里外多少大小新旧真假早晚快慢开关回进出起住爱玩"
                 "吃喝干买")   # v5.9.1：「中午吃什么」「你在干嘛」只剩一个「吃」「干」，不说明在聊哪件事


# ══════════════════════════════════════════════ v5.9.1 常见说法近义表（内置，基础档也有）
# 陪伴聊天里最常见的「换个说法」。这句里出现了组里的一个词（≥2 字的），就去找写着同组其他词的记忆。
# 只收意思基本一样、或者几乎总是在说同一件事的；宁可少收，不让闲聊带进不相干的事。
# 自己的说法用 /同义 加（那套照旧）；这张表管通用的。
SYN_GROUPS: Tuple[Tuple[str, ...], ...] = (
    # 家里人（「我妈」↔ 记忆里的「他妈妈」）
    ("我妈", "妈妈", "老妈", "母亲", "他妈"),
    ("我爸", "爸爸", "老爸", "父亲", "他爸"),
    ("我妹", "妹妹", "他妹"), ("我弟", "弟弟", "他弟"), ("我哥", "哥哥", "他哥"), ("我姐", "姐姐", "他姐"),
    ("外婆", "姥姥"), ("外公", "姥爷"),
    # 对象
    ("对象", "女朋友", "男朋友", "女友", "男友", "另一半"),
    ("老婆", "媳妇", "妻子", "爱人"), ("老公", "丈夫"),
    # 工作
    ("领导", "上司", "老板", "经理", "组长", "主管"),
    ("换工作", "跳槽", "面试", "简历", "离职", "辞职", "找工作", "offer"),
    ("开会", "会议", "例会"),
    # 睡眠 / 身体
    ("失眠", "没睡好", "睡不着", "睡眠", "睡得晚"),
    ("体检", "抽血", "空腹", "血脂", "体检报告"),
    ("感冒", "发烧", "咳嗽", "嗓子疼"),
    ("拉肚子", "肠胃炎", "肚子疼", "呕吐", "吐了"),
    ("没胃口", "不吃东西", "不吃饭", "食欲"),
    ("牙疼", "牙医", "拔牙", "智齿", "补牙"),
    # 运动 / 身材
    ("跑步", "公里", "晨跑", "夜跑", "马拉松"),
    ("健身", "撸铁", "健身房", "练腿"),
    ("羽毛球", "打球", "球拍"),
    ("减肥", "体重", "瘦了", "胖了", "长胖", "掉秤"),
    # 考试 / 证
    ("考研", "复试", "初试", "研究生"),
    ("高考", "高三", "模拟考", "月考"),
    ("考试", "考砸", "挂科", "期末"),
    ("驾照", "科目一", "科目二", "科目三", "练车", "驾校"),
    # 东西
    ("手机", "iphone", "苹果手机", "安卓", "华为手机"),
    ("电脑", "笔记本", "mac", "显卡"),
    # 出门 / 住
    ("出差", "酒店", "机票", "高铁票"),
    ("坐飞机", "飞机", "航班", "机场"),
    ("搬家", "新房子", "租房", "房东", "搬到"),
    ("过年", "春节", "年夜饭", "腊月"),
    # 吃喝玩
    ("吃辣", "能吃辣", "麻辣", "特辣", "辣椒"),
    ("咖啡", "美式", "拿铁"),
    ("游戏", "打游戏", "开黑", "上分"),
    ("吉他", "弹吉他", "练琴"),
    # 宠物（单个「猫」「狗」只当被找的词，不当触发词）
    ("猫咪", "猫猫", "橘猫", "猫"), ("狗狗", "小狗", "狗子", "狗"),
    ("宠物医院", "兽医"),
)


def syn_probes(query: str) -> List[str]:
    """这句话里出现了近义表里的词 → 要额外去找的说法（不含这句里本来就有的）。"""
    q = norm_text(query).lower()
    if not q:
        return []
    out: List[str] = []
    for g in SYN_GROUPS:
        if any(len(w) >= 2 and w in q for w in g):
            for w in g:
                if w not in q and w not in out:
                    out.append(w)
    return out[:24]


# ══════════════════════════════════════════════ v5.9.1 绕弯说法：「我住的地方」「我领导」「我家猫」
# 先查图谱里他的关系（住在 → 长沙、组长是 → 周组长），找到具体的人和物再去找记忆；
# 图谱里没有这条关系，就按常见写法找（「住在」「搬家」）。
# (触发说法, 关系名里带这些字就算, 图谱里没有时直接找的说法；带 "@" 的再顺着找到的人和物走一步)
REL_HINTS: Tuple[Tuple[Tuple[str, ...], Tuple[str, ...], Tuple[str, ...]], ...] = (
    (("住的地方", "住的那边", "住那边", "我们这儿", "我们这边", "我们这里", "我这边", "我这儿",
      "我家附近", "我家那边", "家附近", "我们小区"), ("住",), ("住在", "搬家", "搬到")),
    (("领导", "上司", "老板", "经理", "主管", "组长"), ("组长", "领导", "上司", "老板", "经理", "主管"),
     ("组长", "领导", "上司", "老板", "经理", "主管")),
    (("老家", "家乡", "回家过年"), ("老家", "家乡", "籍贯"), ("老家", "家乡")),
    # 宠物：图谱里没有「养的猫是」时，先找写着「猫」的记忆、认出它叫什么（小橘），再找它的事
    (("猫",), ("猫",), ("猫", "@")),
    (("狗",), ("狗",), ("狗", "@")),
    (("对象", "女朋友", "男朋友", "女友", "男友", "老婆", "老公", "媳妇"),
     ("女朋友", "男朋友", "对象", "老婆", "老公", "伴侣"), ()),
)


def rel_hints(query: str) -> List[Tuple[Tuple[str, ...], Tuple[str, ...]]]:
    """这句话里的绕弯说法 → [(关系名关键字, 没有关系时直接找的说法)]。"""
    q = norm_text(query)
    return [(rels, fb) for trig, rels, fb in REL_HINTS if any(t in q for t in trig)]


# 锚点（罕见词）不能是虚字凑出来的：「到了」「有家」含虚字，「要去」两个字都是动词，再罕见也不说明在聊什么。
# 「他」「过」除外——「吉他」「过年」里它们是实词的一部分
_ANCHOR_STOP = STOP_CHARS - {"他", "过"}


def _anchor_ok(b: str) -> bool:
    if set(b) & _ANCHOR_STOP:
        return False
    return not (b[0] in NON_ANCHOR and b[1] in NON_ANCHOR)


def anchor_df(n_docs: int) -> int:
    """出现在这么多条以内的词算「罕见」：命中一个就足以说明在聊这件事。"""
    return max(3, int(n_docs * 0.02))


def lex_rel(text: str, bi: List[str], uni: List[str], df: Dict[str, int], n_docs: int) -> Tuple[float, List[str]]:
    """字面相关度（0~1）和命中的罕见词。按库里的词频加权：罕见的词说明问题，「喜欢」「地铁」这种不算数。

    - 覆盖度：查询里的词按 idf 加权，有几成在这条记忆里（单字权重打 0.35 折）
    - 锚点：命中一个罕见二元组（库里 ≤ anchor_df 条有）就算 0.65，多一个 +0.15
    - 查询只有一个实字（「胃」「猫呢」）：那个字在就算锚点"""
    t = norm_text(text)
    if not t or not (bi or uni):
        return 0.0, []

    def idf(g):
        return math.log(1.0 + n_docs / (1.0 + df.get(g, 0)))
    den = sum(idf(b) for b in bi) + 0.35 * sum(idf(u) for u in uni)
    num = sum(idf(b) for b in bi if b in t) + 0.35 * sum(idf(u) for u in uni if u in t)
    cov = num / den if den > 0 else 0.0
    lim = anchor_df(n_docs)
    anchors = [b for b in bi if b in t and 0 < df.get(b, 0) <= lim and _anchor_ok(b)]
    if not anchors and len(uni) == 1 and uni[0] in t and uni[0] not in NON_ANCHOR:
        anchors = [uni[0]]
    anc = min(0.95, 0.65 + 0.15 * (len(anchors) - 1)) if anchors else 0.0
    return max(cov, anc), anchors


def bigram_jaccard(a: str, b: str) -> float:
    def grams(s):
        s = norm_text(s)
        return {s[i:i + 2] for i in range(len(s) - 1)} or ({s} if s else set())
    ga, gb = grams(a), grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


def _numbers(t: str) -> set:
    return set(_NUM.findall(t or ""))


def _negated(t: str) -> bool:
    return bool(_NEG.search(t or ""))


def near_duplicate(new: str, old: str, cos: Optional[float] = None) -> bool:
    """新的一句是不是旧的那件事（不带新信息）。

    绝不合并：否定不一致（喜欢 / 不喜欢）、数字不一样（3 岁 / 4 岁）、新的比旧的多了内容。
    合并：去掉标点虚字后一样；新的被旧的包含；字面几乎一样且差的只是虚字；或者向量很近且字面也沾边。"""
    na, nb = norm_text(new), norm_text(old)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if _negated(new) != _negated(old):
        return False
    if _numbers(new) != _numbers(old):
        return False
    if len(na) >= 4 and na in nb:
        return True
    ca, cb = "".join(_segments(_core(new))), "".join(_segments(_core(old)))
    if ca and ca == cb:
        return True
    jac = bigram_jaccard(new, old)
    if jac >= 0.8 and not ((set(ca) - set(cb)) or (set(cb) - set(ca))):
        return True
    extra = set(ca) - set(cb)            # 新句子独有的实字：有就说明多了信息
    if cos is not None and cos >= 0.93 and jac >= 0.3 and len(extra) <= 1:
        return True
    return False


# ══════════════════════════════════════════════ MMR
def mmr(items: List[Any], limit: int, score: Callable[[Any], float],
        sim: Callable[[Any, Any], float], lam: float = 0.72) -> List[Any]:
    """按 λ·分数 − (1−λ)·和已选的最大相似 贪心挑。已经很像的那条往后排，不会被丢掉。"""
    pool = list(items)
    out: List[Any] = []
    while pool and len(out) < limit:
        best, bi = None, 0
        for i, it in enumerate(pool):
            red = max((sim(it, o) for o in out), default=0.0)
            v = lam * score(it) - (1 - lam) * red
            if best is None or v > best:
                best, bi = v, i
        out.append(pool.pop(bi))
    return out


# ══════════════════════════════════════════════ 指代
_REF = re.compile(r"((?<![吉其])他(?![们])|她(?![们])|它|(?:那|这)[只个盆家次件位条天会本部首台辆张双把种款份顿场趟回]|那只|这只|那个|这个|那家|这家|那次|那件|那位|那条|那天|那会|人家|他俩|她俩|"
                  r"那里|那边|上回|上次|之前说的|刚才说的|你说的那)")


def needs_context(query: str) -> bool:
    """这句话本身说不清在聊什么（有指代、或者太短），要靠前面几句。"""
    q = norm_text(query)
    if not q:
        return False
    if _REF.search(query or ""):
        return True
    return len(content_grams(query)) <= 1


# ══════════════════════════════════════════════ 时间（补 parse_when 没有的）
_CN = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "半": 0.5}


def _n(s: str) -> float:
    if s.isdigit():
        return float(s)
    return float(_CN.get(s, 0))


def parse_when_ext(text: str, now: Optional[float] = None, base_parser=None):
    """先用 textutil.parse_when，解析不出再看：去年 / 今年 / N 周前 / N 个月前 / 前几天 / 这几天 / 上上周。
    返回 (start, end) 或 None。"""
    now = now if now is not None else time.time()
    t = text or ""
    if base_parser is not None:
        try:
            r = base_parser(t, now)
            if r:
                return r
        except Exception:
            pass
    lt = time.localtime(now)
    today = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    if "去年" in t:
        return (time.mktime((lt.tm_year - 1, 1, 1, 0, 0, 0, 0, 0, -1)),
                time.mktime((lt.tm_year, 1, 1, 0, 0, 0, 0, 0, -1)))
    if "今年" in t:
        return (time.mktime((lt.tm_year, 1, 1, 0, 0, 0, 0, 0, -1)), now)
    if "上上周" in t or "上上星期" in t:
        monday = today - lt.tm_wday * _DAY
        return (monday - 14 * _DAY, monday - 7 * _DAY)
    m = re.search(r"([\d一两二三四五六七八九十半]+)\s*(?:个)?(周|星期|礼拜)前", t)
    if m:
        n = _n(m.group(1))
        if n:
            c = today - n * 7 * _DAY
            return (c - 3 * _DAY, c + 4 * _DAY)
    m = re.search(r"([\d一两二三四五六七八九十半]+)\s*个?月前", t)
    if m:
        n = _n(m.group(1))
        if n:
            c = today - n * 30 * _DAY
            return (c - 10 * _DAY, c + 10 * _DAY)
    if "前几天" in t or "前两天" in t:
        return (today - 6 * _DAY, today - _DAY)
    if "这几天" in t or "这两天" in t or "最近几天" in t:
        return (today - 3 * _DAY, now)
    return None


# ══════════════════════════════════════════════ v5.5 这句话值不值得记（不调模型，决定要不要花一次整理）
_MEM_SELF = re.compile(
    r"我(?:是|叫|在(?!干|想|吗|呢)|住|养|有(?!点|些|没有)|喜欢|讨厌|不喜欢|不吃|不喝|不能|怕|害怕|对.{1,6}过敏|"
    r"想(?:要|去|换|学|考|买)|要(?:去|换|考|搬|结|辞|买|学|开始)|打算|准备|决定|开始|换了|搬|考上|考了|报名|买了|"
    r"去了|学会|升职|辞职|分手|过敏|戒了|其实|以前|小时候|最近在|每天都|一直在)")
_MEM_REL = re.compile(r"我(?:的|家|妈|爸|妹|姐|哥|弟|老婆|老公|男朋友|女朋友|对象|朋友|同事|老板|组长|领导|"
                      r"室友|同学|老师|猫|狗|儿子|女儿|奶奶|爷爷|外婆|外公)|我们(?:一起|俩|是|认识|在一起)")
# 主语省掉的自述（中文里很常见）：「换了新手机」「打算腊月回去」
_MEM_BARE = re.compile(r"打算|准备|决定|(?:^|[，。！？,\s我周天月年刚又也已经])(?:换了|买了|搬到|搬去|学会|报了|开始学|戒了|养了|辞了|考上)")
_MEM_PLAN_ACT = re.compile(r"有个|有场|要开|开会|约了|安排|回家|回去|回老家|去|来|见|考|交|出发")
_MEM_PLAN = re.compile(r"(?:明天|后天|大后天|下周|下星期|下个月|周[一二三四五六日天]|星期[一二三四五六日天]|"
                       r"\d{1,2}[号日点]|[一二三四五六七八九十]{1,3}月|[零一二三四五六七八九十\d]{1,3}号|腊月|过年|年底|月底|"
                       r"今年|明年|下次)")
_MEM_EVENT = re.compile(r"失眠|生病|发烧|感冒|住院|手术|体检|复查|考试|考研|面试|成绩|过线|上岸|录取|出差|旅行|旅游|搬家|"
                        r"结婚|分手|离职|辞职|升职|加薪|跳槽|换工作|过敏|怀孕|毕业|入职|宠物医院|吐了|拉肚子|看病|"
                        r"生日|纪念日|吵架|和好|去世|买房|买车|租房|涨房租")
# 只是在说眼前的小事（「我准备睡了」「我刚买了杯奶茶」）：没有别的信号时不算
_MEM_TRIVIAL = re.compile(r"睡|洗澡|洗漱|吃饭|出门|上班|下班|休息|走了|回来了|到家|不想了|心情|奶茶|咖啡|外卖|零食|一下")
_MEM_ASK_BOT = re.compile(r"^你.{0,12}(吗|呢|嘛|么|没)[？?！!。~～]*$|^你(喜欢|觉得|说|猜|会|在|是不是|有没有)")


def memorable(text: str, names: Sequence[str] = ()) -> float:
    """他这句话里有没有值得记下的事（关于他、他身边的人和物、计划、喜好、发生了什么）。0~1，不调模型。

    用来决定要不要花一次模型调用去整理：闲聊、问她的话、单纯的情绪（「烦死了」「好累」）不算——
    情绪归心那边管，事实才进长期记忆。"""
    t = (text or "").strip()
    if len(t) < 4 or t.startswith("/"):
        return 0.0
    if _MEM_ASK_BOT.search(t) and not _MEM_SELF.search(t):
        return 0.0
    grams = content_grams(t)
    event = bool(_MEM_EVENT.search(t))
    if len(grams) < (1 if event else 2):
        return 0.0
    sc = 0.0
    if _MEM_SELF.search(t) or _MEM_BARE.search(t):
        sc += 0.5
    if _MEM_REL.search(t):
        sc += 0.45
    if event:
        sc += 0.45
    if _MEM_PLAN.search(t) and len(grams) >= 2:
        sc += 0.45 if _MEM_PLAN_ACT.search(t) else 0.25
    if "《" in t or re.search(r"\d", t):
        sc += 0.15
    if sc <= 0.5 and _MEM_TRIVIAL.search(t) and not (event or _MEM_REL.search(t)):
        sc = min(sc, 0.2)
    for nm in names or ():                 # 提到认识的人 / 物：只加一点，光提名字不算一件事
        if nm and len(nm) >= 2 and nm in t:
            sc += 0.2
            break
    return min(1.0, sc)


# ══════════════════════════════════════════════ v5.10 手动 / 批量记的时候猜是哪一类
_K_TABOO = re.compile(r"(别|不要|不许|千万别|绝对不).{0,6}(提|说|问|碰|开玩笑)|雷区|忌讳|底线")
_K_PREF = re.compile(r"(喜欢|爱吃|爱喝|爱看|爱听|讨厌|不喜欢|不吃|不喝|受不了|最爱|偏爱|过敏|怕)")
_K_HABIT = re.compile(r"(每天|每周|每晚|每早|天天|经常|总是|老是|习惯|一般都|通常)")
_K_FACT = re.compile(r"(住在|老家|生日|属|星座|今年\d+岁|岁了|在.{1,8}(工作|上班|上学|读书)|是.{0,6}(程序员|老师|学生|医生|护士|设计师)|"
                     r"养了|叫|身高|体重|血型|毕业于|专业是|女朋友|男朋友|老婆|老公)")


def guess_kind(text: str) -> str:
    """一句话大概是哪类记忆：taboo / preference / habit / semantic，都不像就是 episodic（经历）。
    只用在没写类别的手动、批量记录上；写了「好 / 忌 / 实」的照写的来。"""
    t = text or ""
    if _K_TABOO.search(t):
        return "taboo"
    if re.search(r"(叫我|喊我|管我叫|称呼我)", t):
        return "address"
    if _K_HABIT.search(t):
        return "habit"
    if _K_PREF.search(t):
        return "preference"
    if _K_FACT.search(t) and not re.search(r"今天|昨天|刚才|刚刚|上周|前天|这周|最近", t):
        return "semantic"
    return "episodic"
