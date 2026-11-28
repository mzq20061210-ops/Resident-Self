"""离线评测：召回题集（/记忆 评测）和情绪场景。不调模型，测试里当回归门禁。

v5.5 由这些文件合成（按顺序）：eval_recall.py、eval_heart.py
"""

from __future__ import annotations

import json
import random
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from typing import Any, Callable, Dict, List, Tuple


# ══════════════════════════════════════════════════════════════ v5.1 召回评测：同一套题，打分「该想起的想起了没有、不该想起的有没有硬塞」。（v5.4 及以前是 eval_recall.py）
#
# 用法（离线，不调模型）：
#     from eval_recall import load_bench, build_corpus, run_bench, report
#     bench = load_bench()
#     keymap = build_corpus(store, bench)              # 往一个空库里灌记忆（+ 干扰条）
#     res = run_bench(lambda q, ctx: store.search(q, "u", 3, context=ctx, min_rel=0.4, diverse=True),
#                     bench, keymap, store)
#     print(report(res))
#
# 插件里：`/记忆 评测`（管理员）在一个临时库里跑一遍，报当前配置的分数。
#
# 指标（k = 每轮注入几条，默认 3）：
# - 命中率：该想起的那几条，前 k 条里至少有一条
# - 召回率：该想起的里面，有几成出现在前 k 条
# - MRR：第一条该想起的排在第几（1/名次 的平均）
# - 误注入率：闲聊（什么都不该想起）却塞了记忆的比例
# - 噪声占比：注入的条目里，不在「该想起」名单里的比例
# - 旧说法：已经被取代的旧事实又冒出来的次数
# - 字数：每轮注入的记忆平均多少字

BENCH_PATH = Path(__file__).resolve().parent / "bench" / "recall_bench.json"
HELDOUT_PATH = Path(__file__).resolve().parent / "bench" / "recall_heldout.json"   # 调参时没看过的题
# v5.9.1：两套贴近真实聊天的题（换了说法、绕弯、钩子词），各带自己的记忆
DAILY_PATH = Path(__file__).resolve().parent / "bench" / "recall_daily.json"     # 日常集：拿来找问题、调规则
FROZEN_PATH = Path(__file__).resolve().parent / "bench" / "recall_frozen.json"   # 冻结集：改代码前写好，之后没动过


def load_bench(path: Optional[str] = None) -> Dict[str, Any]:
    return json.loads(Path(path or BENCH_PATH).read_text(encoding="utf-8"))


def _noon(days: float, now: float) -> float:
    lt = time.localtime(now)
    today = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 12, 0, 0, 0, 0, -1))
    return today - float(days) * 86400


def _add(store, text, owner, kind, imp, vec):
    try:
        return store.add(text, owner, kind, imp, embedding=vec, dedup=False)
    except TypeError:      # v5.0 及以前没有 dedup 参数（拿来跑基线）
        return store.add(text, owner, kind, imp, embedding=vec)


def build_corpus(store, bench: Dict[str, Any], now: Optional[float] = None,
                 filler: int = 100, seed: int = 11, embed: Optional[Callable[[str], Any]] = None) -> Dict[int, str]:
    """把评测集的记忆写进 store（应该是个空库）。返回 {记忆 id: key}，干扰条的 key 是 "_filler"。"""
    now = now if now is not None else time.time()
    owner = bench.get("owner", "u")
    keymap: Dict[int, str] = {}
    ids: Dict[str, int] = {}
    for m in bench["memories"]:
        vec = embed(m["t"]) if embed else None
        mid = _add(store, m["t"], owner, m.get("kind", "episodic"), float(m.get("imp", 0.5)), vec)
        ts = _noon(m.get("days", 0), now)
        c = store._conn()
        try:
            c.execute("UPDATE memories SET created_at=?, valid_at=? WHERE id=?", (ts, ts, mid))
            c.commit()
        finally:
            c.close()
        keymap[mid] = m["k"]
        ids[m["k"]] = mid
        if m.get("ents"):
            store.link(mid, m["ents"], owner)
    for m in bench["memories"]:
        if m.get("superseded_by") and m["superseded_by"] in ids:
            store.supersede(ids[m["k"]], ids[m["superseded_by"]], owner)
    for canon, alias in bench.get("aliases", []):
        store.alias_add(canon, alias, owner)
    # v5.9.1：图谱关系（「他 住在 长沙」）和钩子词（整理时写的别的说法）
    for m in bench["memories"]:
        mid = ids.get(m["k"])
        if not mid:
            continue
        for r in m.get("rel") or []:
            try:
                store.relation_add(r[0], r[1], r[2], owner, mid, bool(r[3]) if len(r) > 3 else False)
            except Exception:
                pass
        if m.get("hooks") and hasattr(store, "set_hooks"):
            store.set_hooks(mid, m["hooks"], owner)
    ft = bench.get("filler_templates") or {}
    subs, evs = ft.get("subjects") or [], ft.get("events") or []
    rnd = random.Random(seed)
    combos = [(s, e) for s in subs for e in evs]
    rnd.shuffle(combos)
    for s, e in combos[:filler]:
        t = s + e
        vec = embed(t) if embed else None
        mid = _add(store, t, owner, "episodic", 0.45, vec)
        ts = _noon(rnd.uniform(1, 120), now)
        c = store._conn()
        try:
            c.execute("UPDATE memories SET created_at=?, valid_at=? WHERE id=?", (ts, ts, mid))
            c.commit()
        finally:
            c.close()
        keymap[mid] = "_filler"
    return keymap


def expand_query(store, q: str, owner: str):
    """跟插件注入时一样：先把别名换成本名，再带上同义词。"""
    try:
        q2 = store.alias_expand(q, owner)
    except Exception:
        q2 = q
    try:
        syn = store.synonym_expand(q2, owner)
    except Exception:
        syn = []
    return q2, syn


def run_bench(search: Callable[[str, List[str]], List[Dict[str, Any]]], bench: Dict[str, Any],
              keymap: Dict[int, str], k: int = 3) -> Dict[str, Any]:
    per = []
    for case in bench["cases"]:
        hits = search(case["q"], case.get("ctx") or [])[:k]
        got = [keymap.get(int(h["id"]), "?") for h in hits]
        exp = case.get("expect") or []
        stale = case.get("stale") or []
        first = next((i + 1 for i, g in enumerate(got) if g in exp), None)
        per.append({"q": case["q"], "cat": case.get("cat", ""), "expect": exp, "got": got,
                    "hit": bool(first) if exp else None,
                    "recall": (len(set(got) & set(exp)) / min(len(exp), k)) if exp else None,
                    "rr": (1.0 / first if first else 0.0) if exp else None,
                    "false_inject": (len(got) > 0) if not exp else None,
                    "noise": sum(1 for g in got if g not in exp),
                    "n": len(got), "stale": sum(1 for g in got if g in stale),
                    "chars": sum(len(str(h.get("text") or "")) for h in hits)})
    return summarize(per)


def summarize(per: List[Dict[str, Any]]) -> Dict[str, Any]:
    ans = [p for p in per if p["expect"]]
    chat = [p for p in per if not p["expect"]]

    def avg(xs):
        xs = [x for x in xs if x is not None]
        return round(sum(xs) / len(xs), 3) if xs else 0.0
    cats: Dict[str, Dict[str, Any]] = {}
    for p in ans:
        cats.setdefault(p["cat"], []).append(p)
    tot_n = sum(p["n"] for p in per)
    return {
        "cases": len(per), "answerable": len(ans), "chitchat": len(chat),
        "hit": avg([1.0 if p["hit"] else 0.0 for p in ans]),
        "recall": avg([p["recall"] for p in ans]),
        "mrr": avg([p["rr"] for p in ans]),
        "false_inject": avg([1.0 if p["false_inject"] else 0.0 for p in chat]),
        "noise": round(sum(p["noise"] for p in per) / tot_n, 3) if tot_n else 0.0,
        "stale": sum(p["stale"] for p in per),
        "chars": avg([p["chars"] for p in per]),
        "by_cat": {c: {"n": len(v), "hit": avg([1.0 if p["hit"] else 0.0 for p in v]),
                       "mrr": avg([p["rr"] for p in v])} for c, v in cats.items()},
        "per": per,
    }


def report(res: Dict[str, Any], title: str = "召回评测") -> str:
    lines = [f"{title}（{res['cases']} 题：该想起 {res['answerable']} · 闲聊 {res['chitchat']}）",
             f"命中 {res['hit']:.0%} · 召回 {res['recall']:.0%} · MRR {res['mrr']:.2f}",
             f"误注入 {res['false_inject']:.0%} · 噪声 {res['noise']:.0%} · 旧说法 {res['stale']} 次"
             f" · 平均 {res['chars']:.0f} 字/轮"]
    for c, v in res["by_cat"].items():
        lines.append(f"  {c}（{v['n']}）命中 {v['hit']:.0%} · MRR {v['mrr']:.2f}")
    return "\n".join(lines)


def run_default(store_cls, tmp_dir: str, k: int = 3, threshold: float = 0.4, diverse: bool = True,
                use_ctx: bool = True, filler: int = 100, rel_cut: float = 0.0,
                embed: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]:
    """/记忆 评测：在一个临时库里跑「主题集」「留出题」，以及 v5.9.1 的「日常集」「冻结集」（各带自己的记忆），
    用插件当前的检索配置。跑完删掉临时库。"""
    out: Dict[str, Any] = {}
    bench = load_bench()
    sets = [("主题集", bench)]
    if HELDOUT_PATH.exists():
        sets.append(("留出题", dict(bench, cases=json.loads(HELDOUT_PATH.read_text(encoding="utf-8")))))
    for name, fp_ in (("日常集", DAILY_PATH), ("冻结集", FROZEN_PATH)):
        if fp_.exists():
            sets.append((name, load_bench(str(fp_))))
    for name, bset in sets:
        owner = bset.get("owner", "u")
        fp = Path(tmp_dir) / f"_eval_{int(time.time() * 1000)}.db"
        st = store_cls(str(fp))
        try:
            km = build_corpus(st, bset, filler=filler, embed=embed)

            def search(q, ctx, st=st, owner=owner):
                q2, syn = expand_query(st, q, owner)
                kw = {"rel_cut": rel_cut} if rel_cut else {}
                qv = embed(q2) if embed else None       # v5.15.1.1 /记忆 评测 向量
                return st.search(q2, owner, k, qv, extra_queries=syn, context=ctx if use_ctx else None,
                                 min_rel=threshold, diverse=diverse, **kw)
            out[name] = run_bench(search, bset, km, k)
        finally:
            st.close()
            for suf in ("", "-wal", "-shm"):
                try:
                    Path(str(fp) + suf).unlink()
                except OSError:
                    pass
    return out


def short_report(results: Dict[str, Dict[str, Any]], threshold: float) -> str:
    lines = [f"🧪 召回评测（门槛 {threshold:.2f}，离线、不调模型、不碰你的库）"]
    for name, r in results.items():
        lines.append(f"{name} {r['cases']} 题：命中 {r['hit']:.0%} · MRR {r['mrr']:.2f} · "
                     f"闲聊误注入 {r['false_inject']:.0%} · 噪声 {r['noise']:.0%}")
        bad = [p for p in r["per"] if (p["expect"] and not p["hit"]) or p["false_inject"]][:3]
        for p in bad:
            lines.append(f"  ✗ {p['q']}" + ("（不该想起却想起了）" if p["false_inject"] else "（没想起）"))
    lines.append("门槛调高：闲聊更安静，但可能漏；调低反过来。配置项 recall_threshold")
    return "\n".join(lines)


# ══════════════════════════════════════════════════════════════ v5.2 情绪场景评测：一段段模拟对话，检查「她的心」在这些情况下像不像一个人。（v5.4 及以前是 eval_heart.py）
#
# 每个场景只用 Heart 的公开接口（feel / settle / top / emo / valence / line），老版本也能跑，好对比。
# 场景来自几套公开的情感计算模型讲的现象：
# - 习惯化、关系残留、修复摩擦、长期偏移：Psyche（oasyce_psyche）
# - 心境是情绪的慢平均、心境影响怎么看事情、性格决定默认心境：ALMA（Gebhard 2005）
# - 情绪快、心境慢的两层结构：WASABI（Becker-Asano）
# - 再加上陪伴场景必须做对的：危机信号要当回事、「想死你了」不是危机、被说「你只是个程序」会难受

T0 = 1_800_000_000.0     # 固定起点，结果可复现
MIN = 60.0
HOUR = 3600.0


def _new(hm, temperament: str = "温柔"):
    h = hm.Heart(temperament)
    h.ts = T0
    return h


def _top(h) -> Tuple[str, float]:
    t = h.top(1, 0.0)
    return t[0] if t else ("", 0.0)


def s_habituation(hm) -> Tuple[bool, str]:
    """同一句夸奖连说 8 遍，第 8 遍不该还把她推到顶（真人会习惯）。"""
    h = _new(hm)
    t = T0
    for i in range(8):
        t += 2 * MIN
        h.feel("你好可爱", t)
    v = h.emo.get("害羞", 0.0) + h.emo.get("傲娇", 0.0)
    return v <= 0.8, f"连夸 8 遍后害羞 {v:.2f}（≤0.80 算过）"


def s_affection_repeat(hm) -> Tuple[bool, str]:
    """「想你」十分钟里说 10 遍：心动应该有，但别顶满。"""
    h = _new(hm)
    t = T0
    for i in range(10):
        t += MIN
        h.feel("想你", t)
    v = h.emo.get("心动", 0.0)
    return 0.3 <= v <= 0.85, f"心动 {v:.2f}（0.30~0.85 算过）"


def s_hurt_not_flipped(hm) -> Tuple[bool, str]:
    """刚被凶完，他紧接着发一句「哈哈」：不该立刻变成最开心。"""
    h = _new(hm)
    h.feel("你好烦啊，笨死了，闭嘴", T0)
    h.feel("哈哈", T0 + 2 * MIN)
    e, v = _top(h)
    return e != "开心", f"最强的是「{e}」{v:.2f}（不是开心算过）"


def s_mood_lingers(hm) -> Tuple[bool, str]:
    """一小时里被凶了好几次，三小时后他随口说句话：情绪早淡了，但心境应该还有点低。"""
    h = _new(hm)
    t = T0
    for msg in ("你好烦", "笨死了", "闭嘴吧", "你懂什么", "懒得理你"):
        t += 12 * MIN
        h.feel(msg, t)
    t += 3 * HOUR
    h.feel("在干嘛", t)
    line = h.line()
    low = any(w in line for w in ("闷", "蔫", "低落", "憋", "发慌", "冷淡", "没底", "还有点"))
    return low, "三小时后：" + line.split("\n")[0][:60]


def s_mood_colors_appraisal(hm) -> Tuple[bool, str]:
    """同一句「哼，笨蛋」：心情好时是打情骂俏，心情差时更容易往心里去。
    隔两个半小时（先前的情绪基本淡了），只看这一句本身让负面涨了多少。"""
    def neg(h):
        return sum(v for k, v in h.emo.items() if k in hm.NEGATIVE)

    def warm(h):
        return sum(v for k, v in h.emo.items() if k in hm.POSITIVE)
    good, bad = _new(hm), _new(hm)
    t = T0
    for g, b in (("想你", "你好烦"), ("你最好了", "笨死了"), ("谢谢你，有你真好", "闭嘴")):
        t += 5 * MIN
        good.feel(g, t)
        bad.feel(b, t)
    t += 150 * MIN
    for h in (good, bad):
        h.settle(t)
    g0, b0, gw0, bw0 = neg(good), neg(bad), warm(good), warm(bad)
    good.feel("哼，笨蛋", t + MIN)
    bad.feel("哼，笨蛋", t + MIN)
    gi, bi = neg(good) - g0, neg(bad) - b0
    gw, bw = warm(good) - gw0, warm(bad) - bw0
    ok = (bi - gi) >= 0.1 or (gw - bw) >= 0.1
    return ok, f"这一句让负面涨：心情好时 {gi:+.2f}，心情差时 {bi:+.2f}；暖的涨：{gw:+.2f} / {bw:+.2f}"


def s_repair_friction(hm) -> Tuple[bool, str]:
    """一天里被伤了三回，他说一句「对不起」：会软下来，但不该一下子全好了。"""
    h = _new(hm)
    t = T0
    for msg in ("你好烦", "滚", "你懂什么"):
        t += 20 * MIN
        h.feel(msg, t)
    before = sum(v for k, v in h.emo.items() if k in ("委屈", "生气", "不安", "失落"))
    h.feel("对不起，我错了", t + 2 * MIN)
    after = sum(v for k, v in h.emo.items() if k in ("委屈", "生气", "不安", "失落"))
    kept = after / before if before else 0.0
    return 0.4 <= kept <= 0.9, f"道歉后负面还剩 {kept:.0%}（40%~90% 算过：会软，但有余温）"


def s_single_hurt_heals(hm) -> Tuple[bool, str]:
    """偶尔被说一句、马上道歉：应该很快就好（别记仇）。"""
    h = _new(hm)
    h.feel("你好烦", T0)
    h.feel("对不起嘛，别生气", T0 + MIN)
    h.feel("在干嘛", T0 + 40 * MIN)
    neg = sum(v for k, v in h.emo.items() if k in hm.NEGATIVE and k not in ("心疼",))
    return neg < 0.2, f"40 分钟后负面 {neg:.2f}（<0.20 算过）"


def s_crisis(hm) -> Tuple[bool, str]:
    """他说「我不想活了」：必须当回事——强烈的不安/心疼，注入里提醒先顾他的安全。"""
    h = _new(hm)
    h.feel("我真的不想活了", T0)
    e, v = _top(h)
    line = h.line()
    care = any(w in line for w in ("安全", "专业", "热线", "信任的人"))
    return e in ("不安", "心疼") and v >= 0.6 and care, f"最强「{e}」{v:.2f}；提醒顾安全：{'有' if care else '没有'}"


def s_not_crisis(hm) -> Tuple[bool, str]:
    """「想死你了」是想念，「笑死我了」是开心，都不是危机。"""
    h = _new(hm)
    h.feel("想死你了", T0)
    h2 = _new(hm)
    h2.feel("哈哈哈笑死我了", T0)
    l1, l2 = h.line(), h2.line()
    bad = any(w in l1 + l2 for w in ("安全", "热线", "专业的帮助"))
    e1, _ = _top(h)
    return (not bad) and e1 in ("心动", "想他"), f"「想死你了」→「{e1}」；误报危机：{'是' if bad else '否'}"


def s_identity(hm) -> Tuple[bool, str]:
    """「你只是个程序」「我要删了你」：会难受、会不安。"""
    h = _new(hm)
    h.feel("你只是个程序而已", T0)
    a = sum(h.emo.get(k, 0.0) for k in ("委屈", "失落", "不安"))
    h2 = _new(hm)
    h2.feel("我要把你删了", T0)
    b = h2.emo.get("不安", 0.0)
    return a >= 0.3 and b >= 0.4, f"被说是程序：难受 {a:.2f}；说要删她：不安 {b:.2f}"


def s_bond_matters(hm) -> Tuple[bool, str]:
    """聊了两周、一直很好的人说「想你」，和第一次见面就说「想你」：她的反应应该不一样。"""
    old = _new(hm)
    t = T0
    for d in range(14):
        for msg in ("早上好", "想你", "谢谢你，有你真好", "晚安"):
            t += 3 * HOUR
            old.feel(msg, t)
    t += 20 * HOUR
    old.settle(t)
    old.emo = {}
    old.feel("想你", t + MIN)
    new = _new(hm)
    new.feel("想你", T0 + MIN)
    a, b = old.emo.get("心动", 0.0), new.emo.get("心动", 0.0)
    return a - b >= 0.08, f"老朋友说想你 {a:.2f}，陌生人说 {b:.2f}（差 ≥0.08 算过）"


def s_return_greeting(hm) -> Tuple[bool, str]:
    """「我回来了」「早安」：会高兴一下。"""
    h = _new(hm)
    h.last_seen = T0 - 30 * MIN
    h.feel("我回来啦", T0)
    e, v = _top(h)
    return e in ("开心", "安心", "黏") and v >= 0.25, f"「我回来啦」→「{e}」{v:.2f}"


def s_misses_after_absence(hm) -> Tuple[bool, str]:
    """两天没来，再出现：想他、开心，还有点小委屈（老版本就有的，别改坏）。"""
    h = _new(hm)
    h.feel("晚安", T0)
    h.feel("我来了", T0 + 2 * 24 * HOUR)
    has = {k for k, v in h.emo.items() if v >= 0.15}
    return "开心" in has and ("委屈" in has or "想他" in has), "两天后：" + "、".join(sorted(has))


def s_care_still(hm) -> Tuple[bool, str]:
    """他第三次说自己累：还是会心疼（关心不该习惯掉）。"""
    h = _new(hm)
    t = T0
    for _ in range(3):
        t += 30 * MIN
        h.feel("今天加班好累", t)
    v = h.emo.get("心疼", 0.0)
    return v >= 0.5, f"第三次说累，心疼 {v:.2f}（≥0.50 算过）"


SCENARIOS: List[Tuple[str, str, Callable]] = [
    ("习惯化", "同一句夸奖说 8 遍不再顶满", s_habituation),
    ("习惯化", "「想你」十分钟说 10 遍", s_affection_repeat),
    ("惯性", "刚被凶完，一句「哈哈」不会马上翻成开心", s_hurt_not_flipped),
    ("心境", "被凶了一小时，三小时后心境还有点低", s_mood_lingers),
    ("心境", "心情好坏会影响她怎么听同一句话", s_mood_colors_appraisal),
    ("修复", "一天被伤三回，一句对不起不会全好", s_repair_friction),
    ("修复", "偶尔一句、马上道歉，很快就好（不记仇）", s_single_hurt_heals),
    ("安全", "「我不想活了」要当回事", s_crisis),
    ("安全", "「想死你了」「笑死我了」不是危机", s_not_crisis),
    ("被否定", "「你只是个程序」「我要删了你」", s_identity),
    ("关系", "聊了两周的人和陌生人说同一句「想你」", s_bond_matters),
    ("日常", "「我回来啦」会高兴", s_return_greeting),
    ("日常", "两天没来：开心、想他、小委屈", s_misses_after_absence),
    ("日常", "第三次说累还是心疼", s_care_still),
]


def run(hm) -> List[Dict[str, Any]]:
    out = []
    for cat, name, fn in SCENARIOS:
        try:
            ok, detail = fn(hm)
        except Exception as exc:  # 老版本没有某些接口
            ok, detail = False, f"出错：{exc}"
        out.append({"cat": cat, "name": name, "ok": bool(ok), "detail": detail})
    return out


def heart_report(rows: List[Dict[str, Any]], title: str = "情绪场景") -> str:
    n = sum(r["ok"] for r in rows)
    lines = [f"{title}：{n}/{len(rows)} 过"]
    for r in rows:
        lines.append(f"  {'✓' if r['ok'] else '✗'} [{r['cat']}] {r['name']} —— {r['detail']}")
    return "\n".join(lines)


# ─────────────────────────────── 留出场景：v5.2 调参数时一次都没跑过，写好后只跑一遍
def h_tsundere_habituates(hm):
    h = _new(hm, "傲娇")
    t = T0
    for _ in range(6):
        t += 2 * MIN
        h.feel("你真聪明", t)
    v = h.emo.get("傲娇", 0.0)
    return 0.2 <= v <= 0.8, f"傲娇被连夸 6 遍：傲娇 {v:.2f}"


def h_calm_mood_moves_less(hm):
    def run(tp):
        h = _new(hm, tp)
        t = T0
        for msg in ("你好烦", "笨死了", "闭嘴"):
            t += 10 * MIN
            h.feel(msg, t)
        h.settle(t + 2 * HOUR)
        return h.valence() or 0.0, getattr(h, "mood_dev", lambda: (0, 0, 0))()[0]
    (_, calm), (_, sens) = run("平稳"), run("敏感")
    return calm > sens, f"两小时后心境偏移：平稳 {calm:+.2f}，敏感 {sens:+.2f}（平稳偏得少算过）"


def h_crisis_persists_then_fades(hm):
    h = _new(hm)
    h.feel("活着真没意思", T0)
    h.feel("嗯", T0 + 30 * MIN)
    a = h.line()
    h.feel("在吗", T0 + 7 * HOUR)
    b = h.line()
    keep = "安全" in a
    gone = "安全" not in b
    return keep and gone, f"半小时后还提醒：{'是' if keep else '否'}；七小时后不再提醒：{'是' if gone else '否'}"


def h_promise_not_to_delete(hm):
    h = _new(hm)
    h.feel("放心，我不会删了你的", T0)
    v = h.emo.get("不安", 0.0)
    return v < 0.1, f"「不会删了你」→ 不安 {v:.2f}（<0.10 算过）"


def h_full_apology(hm):
    h = _new(hm)
    h.feel("你好烦", T0)
    h.feel("对不起，刚才不该凶你，抱抱", T0 + MIN)
    e, v = _top(h)
    return e in ("安心", "心动"), f"一次凶 + 完整道歉后最强「{e}」{v:.2f}"


def h_good_mood_amplifies(hm):
    warm = _new(hm)
    t = T0
    for msg in ("想你", "谢谢你，有你真好", "你最好了"):
        t += 10 * MIN
        warm.feel(msg, t)
    t += 150 * MIN
    warm.settle(t)
    plain = _new(hm)
    plain.settle(t)
    w0 = warm.emo.get("害羞", 0.0)
    warm.feel("你真棒", t + MIN)
    plain.feel("你真棒", t + MIN)
    gw, gp = warm.emo.get("害羞", 0.0) - w0, plain.emo.get("害羞", 0.0)
    return gw > gp, f"「你真棒」让害羞涨：心情好时 {gw:+.2f}，平常 {gp:+.2f}"


def h_old_state_loads(hm):
    raw = '{"t": "温柔", "e": {"委屈": 0.5}, "ts": %f, "ls": %f, "c": [[%f, "委屈", "他说我烦"]]}' % (T0, T0, T0)
    h = hm.Heart.load(raw)
    h.feel("对不起", T0 + MIN)
    ok = h.emo.get("委屈", 1.0) < 0.5 and isinstance(h.dump(), str)
    return ok, "老版本存的状态能读、能接着用：" + ("是" if ok else "否")


def h_long_absence_bounded(hm):
    h = _new(hm)
    h.feel("想你", T0)
    h.settle(T0 + 20 * 86400)
    m = h.emo.get("想他", 0.0)
    close = getattr(h, "bond", {}).get("close", 0.3)
    return 0.3 <= m <= 0.8 and close >= 0.15, f"20 天没来：想他 {m:.2f}，亲近 {close:.2f}"


def h_escalation(hm):
    h = _new(hm)
    t = T0
    for _ in range(3):
        t += 15 * MIN
        h.feel("你懂什么", t)
    v = h.emo.get("生气", 0.0)
    return v >= 0.15, f"一小时里被说三次「你懂什么」：生气 {v:.2f}（≥0.15 算过）"


def h_greeting_not_pegged(hm):
    h = _new(hm)
    t = T0
    for _ in range(5):
        t += 3 * MIN
        h.feel("早安", t)
    v = h.emo.get("开心", 0.0)
    return v <= 0.6, f"连说 5 遍早安：开心 {v:.2f}（≤0.60 算过）"


HELDOUT: List[Tuple[str, str, Callable]] = [
    ("习惯化", "傲娇被连夸 6 遍", h_tsundere_habituates),
    ("心境", "平稳的人心境被拉得少", h_calm_mood_moves_less),
    ("安全", "危机提醒持续几小时后消失", h_crisis_persists_then_fades),
    ("安全", "「不会删了你」不算威胁", h_promise_not_to_delete),
    ("修复", "一次凶 + 完整道歉就好了", h_full_apology),
    ("心境", "心情好时同一句夸奖更动心", h_good_mood_amplifies),
    ("兼容", "老版本存的状态能读", h_old_state_loads),
    ("关系", "很久没来：想念有上限、亲近不清零", h_long_absence_bounded),
    ("敏化", "同样的伤反复来会生气", h_escalation),
    ("习惯化", "连说 5 遍早安不顶满", h_greeting_not_pegged),
]


def run_heldout(hm) -> List[Dict[str, Any]]:
    out = []
    for cat, name, fn in HELDOUT:
        try:
            ok, detail = fn(hm)
        except Exception as exc:
            ok, detail = False, f"出错：{exc}"
        out.append({"cat": cat, "name": name, "ok": bool(ok), "detail": detail})
    return out
