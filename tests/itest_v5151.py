"""v5.15.1 集成测试（参考脚本）：用真插件（假的 AstrBot）跑这次加的几样。

跑法：这个脚本依赖开发环境里的 itest 工具（WORKSPACE_DIR/tmp/itest.py：mock 的 astrbot、加载器、mk/turn/dyn/close/FAKE），
不能直接 pytest。在那个环境里：exec(open(本文件).read())，然后调 run_all() —— 每一项打印「✓/✗ 名字 详情」，返回 (过, 总)。
覆盖：
  a 对话历史同步：告别时去掉挽留 → AstrBot 历史里那条也换掉；没有 conversation_manager 时 noapi 不报错；最后一条对不上不改
  b 他要列点：发出去的保留序号、去掉套话
  c 提醒句上限 nudge_max：一轮提醒句不超过 3；nudge_max=0 不限
  d 多次撤销整理：连整理两次，撤两次分别撤掉第二次、第一次，第三次说没有能撤的
  e 决策模型熔断：连着 3 次失败歇半小时，第 4 次不再调 ask；没有 DecisionScoreAnswer 时按 score 属性认答案
  f /自检 的真机接口核对几行（顺带：_run 方法没被同名属性盖掉——v5.14 起的老问题）
"""
exec(open(WORKSPACE_DIR + "/tmp/itest.py", encoding="utf-8").read())
import asyncio, json, time


async def turn(P, q, ctx=None, ts="own"):          # 超时放宽到 120 秒（沙箱慢）
    ev = Ev(q)
    rq = Req(ctx, own_ts() if ts == "own" else ts)
    await asyncio.wait_for(P.inject_self_block(ev, rq), 120)
    return ev, rq


class Plain:
    def __init__(self, text): self.text = text


RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(("✓ " if ok else "✗ ") + name + ("  —— " + str(detail) if detail else ""))
    return ok


# ─────────────────────────────── 假的 conversation_manager
class Conv:
    def __init__(self, history): self.history = history


class FakeCM:
    def __init__(self, history):
        self.hist = json.dumps(history, ensure_ascii=False)
        self.updates = []

    async def get_curr_conversation_id(self, umo):
        return "cid-1"

    async def get_conversation(self, umo, cid):
        return Conv(self.hist)

    async def update_conversation(self, umo, conversation_id, history=None, **kw):
        self.updates.append((umo, conversation_id, history))
        self.hist = json.dumps(history, ensure_ascii=False)

    def last_assistant(self):
        h = json.loads(self.hist)
        a = [x for x in h if x.get("role") == "assistant"]
        return a[-1]["content"] if a else None


async def reply_flow(P, q, reply, cm=None):
    """一整轮：注入 → 模型回 reply → auto_capture（会写回 completion_text）→ 历史里存的是模型回的 → 发送前把关 → 后台同步历史。"""
    ev, rq = await turn(P, q)
    resp = Resp(reply)
    await asyncio.wait_for(P.auto_capture(ev, resp), 120)
    if cm is not None:          # AstrBot 存历史用的是模型的原话（这里模拟它存的是最初那句）
        h = json.loads(cm.hist)
        h += [{"role": "user", "content": q}, {"role": "assistant", "content": reply}]
        cm.hist = json.dumps(h, ensure_ascii=False)
    chain = [Plain(resp.completion_text)]
    P._guard_reply(ev, chain)
    sent = "".join(c.text for c in chain if type(c).__name__ == "Plain")
    tasks = list(getattr(P, "_hist_tasks", []) or [])
    res = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 30) if tasks else []
    return ev, resp, sent, res


# ─────────────────────────────── a 对话历史同步
def test_a():
    P = mk(name="it5151a")
    try:
        cm = FakeCM([{"role": "user", "content": "今天好累"}, {"role": "assistant", "content": "抱抱你"}])
        P.context.conversation_manager = cm
        reply = "晚安呀，再陪我一会儿嘛，好不好～"
        ev, resp, sent, res = asyncio.run(reply_flow(P, "晚安", reply, cm))
        last = cm.last_assistant()
        hooked = M_persona.guilt_hook(str(last))
        check("a1 告别去挽留：发出去的没有挽留", not M_persona.guilt_hook(sent), sent)
        check("a2 auto_capture 写回 completion_text / 记下原句",
              resp.completion_text != reply and getattr(ev, "_self_block_raw", "") == reply,
              f"completion_text={resp.completion_text!r}")
        check("a3 历史里那条换掉了（fixed/same）且没有挽留话", res and res[0] in ("fixed", "same") and not hooked
              and str(last) == sent, f"结果={res} 历史={last!r} 更新次数={len(cm.updates)}")
        # 没有 conversation_manager
        P.context.conversation_manager = None
        r = asyncio.run(P._sync_history(Ev("晚安"), [reply], sent, tries=1, wait=0))
        check("a4 没有 conversation_manager → noapi 不报错", r == "noapi", r)
        # 最后一条对不上：不改
        cm2 = FakeCM([{"role": "user", "content": "晚安"}, {"role": "assistant", "content": "明天见，早点睡"}])
        P.context.conversation_manager = cm2
        r = asyncio.run(P._sync_history(Ev("晚安"), [reply], sent, tries=2, wait=0))
        check("a5 最后一条对不上 → 不改", r == "miss" and not cm2.updates and cm2.last_assistant() == "明天见，早点睡", r)
        n = P._talker_n
        check("a6 计数", n.get("hist_fix", 0) + n.get("hist_same", 0) >= 1 and n.get("hist_noapi", 0) >= 1
              and n.get("hist_miss", 0) >= 1, {k: n.get(k, 0) for k in ("hist_fix", "hist_same", "hist_noapi", "hist_miss")})
    finally:
        try:
            P.context.conversation_manager = None
        except Exception:
            pass
        close(P)


# ─────────────────────────────── b 他要列点
def test_b():
    P = mk(name="it5151b")
    try:
        q = "帮我列一下周末要做的事，分点写"
        reply = "以下是周末要做的事：\n1. 打扫房间\n2. 去超市买菜\n3. 看一部电影\n希望对你有帮助！"
        ev, resp, sent, res = asyncio.run(reply_flow(P, q, reply))
        check("b1 他要列点：序号留着", all(x in sent for x in ("1.", "2.", "3.")), sent)
        check("b2 套话去掉", "希望对你有帮助" not in sent, sent)
        ev, resp, sent2, res = asyncio.run(reply_flow(P, "周末好无聊", reply))
        check("b3 他没要列点：照旧并成说话的样子", "1." not in sent2 and "希望对你有帮助" not in sent2, sent2)
    finally:
        close(P)


M_persona = main._persona if hasattr(main, "_persona") else load("persona")


# ─────────────────────────────── c 提醒句上限
def _nudges(d):
    """数这一轮的提醒句：「这一句怎么接」+ 括号包着的整行（道别、关心、别复读、结尾提醒），开头那句说明不算。"""
    n = 0
    for line in d.split("\n"):
        s = line.strip()
        if s.startswith("【这一句怎么接】"):
            n += 1
        elif s.startswith("（") and s.endswith("）") and not s.startswith("（这是我"):
            n += 1
    return n


C_SEQ = [("今天好难过", "哎呀抱抱你，怎么啦？"), ("工作又被骂了", "哎呀抱抱你，怎么啦？不哭不哭"),
         ("真的好烦", "哎呀抱抱你，怎么啦？我在呢"), ("我好难过，只有你懂我，先睡了晚安", None)]


async def _conv(P, seq):
    last = None
    for q, r in seq:
        ev, rq = await turn(P, q)
        if r:
            await P.auto_capture(ev, Resp(r))
        last = (ev, rq)
    return last


def test_c():
    P = mk({"anchor_every": 1}, name="it5151c")
    try:
        ev, rq = asyncio.run(_conv(P, C_SEQ))
        n3, cut = _nudges(dyn(rq)), P._talker_n.get("nudge_cut", 0)
        check("c1 默认 nudge_max=3：提醒句 ≤ 3，且确实去掉过", n3 <= 3 and cut >= 1, f"提醒句 {n3} · 去掉 {cut}")
        check("c2 告别那句留着", "要走了" in dyn(rq), "")
    finally:
        close(P)
    P = mk({"anchor_every": 1, "nudge_max": 0}, name="it5151c0")
    try:
        ev, rq = asyncio.run(_conv(P, C_SEQ))
        n0, cut0 = _nudges(dyn(rq)), P._talker_n.get("nudge_cut", 0)
        check("c3 nudge_max=0 不限：提醒句 > 3、一句没去", n0 > 3 and cut0 == 0, f"提醒句 {n0} · 去掉 {cut0}")
    finally:
        close(P)


# ─────────────────────────────── d 多次撤销整理
class CEv(Ev):
    def plain_result(self, t): return t


async def _cmd(gen):
    out = []
    async for r in gen:
        out.append(str(r))
    return "\n".join(out)


def test_d():
    P = mk(name="it5151d")
    try:
        owner = P._owner(Ev("x"))
        FAKE["out"] = json.dumps({"ops": [{"op": "ADD", "text": "他住在杭州", "kind": "semantic", "weight": 0.6,
                                           "entities": ["杭州"]}]}, ensure_ascii=False)
        r1 = P._extract_sync(owner, [("他", "我住在杭州，最近有点冷"), ("我", "那要多穿点呀")])
        time.sleep(1.2)                 # 两次整理的时间戳分开
        FAKE["out"] = json.dumps({"ops": [{"op": "ADD", "text": "他喜欢吃草莓蛋糕", "kind": "preference", "weight": 0.6,
                                           "entities": ["草莓蛋糕"]}]}, ensure_ascii=False)
        r2 = P._extract_sync(owner, [("他", "我最喜欢吃草莓蛋糕了"), ("我", "我也喜欢！")])
        FAKE["out"] = ""

        def texts():
            return [x["text"] for x in P.store.list_by(owner, limit=50)]
        t0 = texts()
        check("d1 两次整理都记上了", "他住在杭州" in t0 and "他喜欢吃草莓蛋糕" in t0 and len(P._journals(owner)) == 2,
              f"{r1} {r2} 记忆={t0}")
        m1 = asyncio.run(_cmd(P.cmd_memory(CEv("/记忆 撤销整理"))))
        t1 = texts()
        check("d2 第一次撤销：撤掉第二次（草莓蛋糕），杭州还在", "他喜欢吃草莓蛋糕" not in t1 and "他住在杭州" in t1
              and "还有 1 次" in m1, m1[:80])
        m2 = asyncio.run(_cmd(P.cmd_memory(CEv("/记忆 撤销整理"))))
        t2 = texts()
        check("d3 第二次撤销：撤掉第一次（杭州）", "他住在杭州" not in t2, m2[:80])
        m3 = asyncio.run(_cmd(P.cmd_memory(CEv("/记忆 撤销整理"))))
        check("d4 第三次：没有能撤的", "没有能撤销" in m3, m3[:60])
    finally:
        FAKE["out"] = ""
        close(P)


# ─────────────────────────────── e 决策模型熔断 + 没有 DecisionScoreAnswer
class _NS:
    pass


class FakeQ:
    def __init__(self, instructions="", criteria=None):
        self.instructions, self.criteria = instructions, list(criteria or [])


class FakeA:
    def __init__(self, score): self.score = score


class BadDecision:
    def __init__(self): self.calls = 0

    async def ask(self, questions, state=None, provider_id=None):
        self.calls += 1
        raise RuntimeError("DecisionError: 假的出错")


class ScoreOnlyDecision:
    """答案只有 score 属性（不是 DecisionScoreAnswer）：第一条没用，第二条正好用得上。"""
    def __init__(self): self.calls = 0

    async def ask(self, questions, state=None, provider_id=None):
        self.calls += 1
        out = {}
        for k in questions:
            a = _NS()
            a.score = 0 if k == "m0" else 2
            out[k] = a
        return out


def _provider(with_answer=True):
    """往加载器缓存里放一个假的 astrbot.api.provider（mock 目录里没有这个模块）。"""
    pv = _NS()
    pv.DecisionScoreQuestion = FakeQ
    if with_answer:
        pv.DecisionScoreAnswer = FakeA
    LOADED["astrbot.api.provider"] = pv


def test_e():
    P = mk(name="it5151e")
    try:
        _provider(True)
        P._decision_cls = None
        d = BadDecision()
        P.context.decision = d
        for _ in range(3):
            r = asyncio.run(P._decide_scores({"a": "有没有用"}, ["没用", "有点", "有用"], {}))
        off = P._dec_off_until > time.time()
        check("e1 连着 3 次失败 → 歇半小时", r is None and off and d.calls == 3
              and P._talker_n.get("decision_off", 0) == 1, f"calls={d.calls} off_until-now={P._dec_off_until - time.time():.0f}s")
        r4 = asyncio.run(P._decide_scores({"a": "有没有用"}, ["没用", "有点", "有用"], {}))
        check("e2 第 4 次不再调 ask", r4 is None and d.calls == 3, f"calls={d.calls}")
        check("e3 计耗时", "决策模型" in P._lat_text(), P._lat_text())
        # 没有 DecisionScoreAnswer：按 score 属性认
        _provider(False)
        P._decision_cls = None
        P._dec_off_until = 0.0
        P._dec_fail = 0
        d2 = ScoreOnlyDecision()
        P.context.decision = d2
        tp = P._decision_types()
        check("e4 只导入得了题目类：决策模型照样开着", bool(tp) and tp[0] is FakeQ and tp[1] is None, str(tp))
        items = [(5, 1, "recall", "他芒果过敏"), (5, 2, "recall", "他下周要考试"), (1, 3, "", "今天几号")]
        out = asyncio.run(P._rerank_items(items, "我下周考试好紧张"))
        check("e5 重排照样能用：没用的那条去掉，别的留着", d2.calls == 1 and [x[3] for x in out] == ["他下周要考试", "今天几号"],
              [x[3] for x in out])
        # 答案不是数字：不认
        class WeirdDecision:
            async def ask(self, questions, state=None, provider_id=None):
                a = _NS(); a.score = "高"
                return {k: a for k in questions}
        P.context.decision = WeirdDecision()
        r6 = asyncio.run(P._decide_scores({"a": "x"}, ["没用", "有用"], {}))
        check("e6 score 不是数字的不认（返回 None，走规则）", r6 is None, r6)
        # 连题目类都导不进来：关掉
        LOADED["astrbot.api.provider"] = _NS()
        P._decision_cls = None
        check("e7 导不进 DecisionScoreQuestion → 决策模型不用", P._decision_types() is None, "")
    finally:
        LOADED.pop("astrbot.api.provider", None)
        try:
            P.context.decision = None
        except Exception:
            pass
        close(P)


# ─────────────────────────────── f /自检 真机接口核对
def test_f():
    P = mk(name="it5151f")
    try:
        _provider(False)
        P._decision_cls = None
        P.context.decision = ScoreOnlyDecision()
        asyncio.run(turn(P, "今天好累"))
        # v5.14 起 __init__ 里有个同名的 dict（self._run）盖掉了 _run 方法：/自检、/约定、记忆工具……一调就 TypeError
        check("f0 _run 还是方法（没被同名属性盖掉）", asyncio.run(P._run(lambda: 42)) == 42, "")
        out = asyncio.run(_cmd(P.self_check(CEv("/自检"))))
        need = ["AstrBot 版本", "拿掉插件工具", "决策模型", "对话历史同步", "回复前要等的"]
        miss = [x for x in need if x not in out]
        check("f1 /自检 里有真机接口核对的几行", not miss, "缺：" + ",".join(miss) if miss else "都有")
        check("f2 没有答案类时自检说明按 score 认", "按答案的 score 认分数" in out, "")
        check("f3 核对没出错", "真机接口核对" not in out or "读不了" not in out, "")
        rows = [ln for ln in out.split("\n") if any(x in ln for x in need + ["提醒句上限"])]
        print("     " + "\n     ".join(rows))
    finally:
        LOADED.pop("astrbot.api.provider", None)
        try:
            P.context.decision = None
        except Exception:
            pass
        close(P)


def run_all(only="abcdef"):
    RESULTS.clear()
    for k in only:
        fn = globals()["test_" + k]
        try:
            fn()
        except Exception as exc:
            import traceback
            check("test_" + k + " 出错", False, repr(exc) + "\n" + traceback.format_exc()[-800:])
    ok = sum(1 for _, o, _ in RESULTS if o)
    print(f"\n集成测试：{ok}/{len(RESULTS)} 过")
    return ok, len(RESULTS)
